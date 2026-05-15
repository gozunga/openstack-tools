#!/usr/bin/env python3
"""
OpenStack Image Metadata Sync Tool

This tool synchronizes metadata properties between OpenStack images.
It preserves all custom properties while filtering out protected system properties
like image ID, checksums, storage locations, etc.

Uses standard OpenStack environment variables:
  OS_AUTH_URL, OS_PROJECT_NAME, OS_USERNAME, OS_PASSWORD, etc.
"""

import sys
import json
import argparse
import openstack
from openstack.exceptions import OpenStackCloudException, ResourceNotFound


# Protected properties that should never be synced
PROTECTED_PROPERTIES = {
    # Identity and references
    'id', 'name', 'file', 'schema', 'self', 'direct_url',

    # Storage and hashing
    'checksum', 'os_hash_algo', 'os_hash_value', 'size', 'virtual_size',

    # Backend storage
    'locations', 'location', 'store', 'stores', 'backend',

    # Timestamps
    'created_at', 'updated_at',

    # Status and state and owner
    'status', 'visibility', 'owner',

    # Format (structural properties)
    'container_format', 'disk_format',

    # Tags (handled separately in OpenStack)
    'tags',
}


def print_verbose(message, verbose=False):
    """Print message only in verbose mode"""
    if verbose:
        print(f"  {message}")


def print_success(message):
    """Print success message with checkmark"""
    print(f"✓ {message}")


def print_error(message):
    """Print error message"""
    print(f"✗ Error: {message}", file=sys.stderr)


def print_warning(message):
    """Print warning message"""
    print(f"⚠ {message}")


def print_dry_run(message):
    """Print dry-run action"""
    print(f"[DRY RUN] {message}")


def print_json_section(title, data, indent=2):
    """Print a formatted JSON section"""
    print(f"\n{title}:")
    print(json.dumps(data, indent=indent, sort_keys=True))


def get_protected_properties():
    """Get set of protected property names (including patterns)"""
    return PROTECTED_PROPERTIES


def filter_syncable_properties(properties, additional_exclude=None):
    """
    Filter out protected properties, returning only syncable ones

    Args:
        properties: dict of image properties
        additional_exclude: set of additional property names to exclude

    Returns:
        dict of syncable properties
    """
    if additional_exclude is None:
        additional_exclude = set()

    protected = get_protected_properties()
    all_excluded = protected | additional_exclude

    syncable = {}
    for key, value in properties.items():
        # Skip if in excluded set
        if key in all_excluded:
            continue

        # Skip if key contains certain patterns (RBD locations, etc.)
        if any(pattern in key.lower() for pattern in ['_location', '_store', 'backend']):
            continue

        syncable[key] = value

    return syncable


def fetch_image_details(conn, image_name_or_id, verbose=False):
    """
    Fetch complete image details including properties

    Returns: (image_object, properties_dict)
    """
    try:
        print_verbose(f"Looking up image: {image_name_or_id}", verbose)
        image = conn.image.find_image(image_name_or_id)

        if not image:
            return None, None

        print_verbose(f"Found image: {image.name} (ID: {image.id})", verbose)

        # Get properties - they're in the image object
        # Filter to get only custom properties (not the standard attributes)
        properties = {}

        # Get all attributes from the image object
        image_dict = image.to_dict() if hasattr(image, 'to_dict') else dict(image)

        # Properties can be in different places depending on API version
        if 'properties' in image_dict:
            properties.update(image_dict['properties'])

        # Also check for direct attributes that are metadata
        metadata_keys = [
            'os_type', 'os_distro', 'os_version', 'architecture',
            'hw_disk_bus', 'hw_vif_model', 'hw_scsi_model', 'hw_video_model',
            'hw_machine_type', 'hw_firmware_type', 'hw_qemu_guest_agent',
            'min_disk', 'min_ram', 'owner', 'visibility', 'protected'
        ]

        for key in metadata_keys:
            if hasattr(image, key) and getattr(image, key) is not None:
                properties[key] = getattr(image, key)

        # Also add any key starting with common prefixes
        for key, value in image_dict.items():
            if any(key.startswith(prefix) for prefix in ['hw_', 'os_', 'vmware_', 'trait:']):
                if value is not None:
                    properties[key] = value

        print_verbose(f"Retrieved {len(properties)} total properties", verbose)

        return image, properties

    except Exception as e:
        print_error(f"Failed to fetch image '{image_name_or_id}': {e}")
        return None, None


def compare_properties(source_props, dest_props):
    """
    Compare source and destination properties

    Returns: dict with keys:
        - 'add': properties to add (in source, not in dest)
        - 'update': properties to update (in both, same value)
        - 'conflict': properties with different values
        - 'keep': properties only in dest (will be kept)
    """
    result = {
        'add': {},
        'update': {},
        'conflict': {},
        'keep': {}
    }

    # Find properties in source
    for key, source_value in source_props.items():
        if key not in dest_props:
            result['add'][key] = source_value
        elif dest_props[key] == source_value:
            result['update'][key] = source_value
        else:
            result['conflict'][key] = {
                'source': source_value,
                'dest': dest_props[key]
            }

    # Find properties only in dest
    for key, dest_value in dest_props.items


                                           ():
        if key not in source_props:
            result['keep'][key] = dest_value

    return result


def show_property_diff(comparison):
    """Display property differences in a readable format"""
    print("\nPlanned Changes:")

    has_changes = False

    # Show additions
    if comparison['add']:
        has_changes = True
        for key, value in sorted(comparison['add'].items()):
            print(f"  + {key}: {json.dumps(value)} (new)")

    # Show updates (same value, just confirming)
    if comparison['update']:
        has_changes = True
        for key, value in sorted(comparison['update'].items()):
            print(f"  = {key}: {json.dumps(value)} (already matches)")

    # Show conflicts
    if comparison['conflict']:
        has_changes = True
        for key, values in sorted(comparison['conflict'].items()):
            print(f"  ~ {key}: {json.dumps(values['dest'])} → {json.dumps(values['source'])} (update)")

    # Show kept properties
    if comparison['keep']:
        for key, value in sorted(comparison['keep'].items()):
            print(f"  = {key}: {json.dumps(value)} (keeping existing)")

    if not has_changes:
        print("  No changes needed - properties already match!")

    return has_changes


def confirm_changes(comparison):
    """
    Ask user to confirm changes

    Returns: True if user confirms, False otherwise
    """
    conflict_count = len(comparison['conflict'])
    add_count = len(comparison['add'])

    if conflict_count > 0:
        print_warning(f"Found {conflict_count} property conflict(s) that will be overwritten")

    if add_count > 0:
        print(f"Will add {add_count} new property(ies)")

    if conflict_count == 0 and add_count == 0:
        # Only updates that already match, no need to confirm
        return True

    try:
        response = input("\nProceed with sync? [y/N]: ").strip().lower()
        return response in ['y', 'yes']
    except (EOFError, KeyboardInterrupt):
        print("\nCancelled by user")
        return False


def validate_image_for_sync(image, verbose=False):
    """
    Validate that an image can be safely updated

    Returns: (is_valid, warnings_list)
    """
    warnings = []

    # Check image status
    status = getattr(image, 'status', None)
    if status != 'active':
        warnings.append(f"Image status is '{status}' (expected 'active'). Updates may fail.")

    # Check if image is protected
    is_protected = getattr(image, 'protected', False)
    if is_protected:
        warnings.append("Image is marked as protected. Updates may be restricted.")

    # Check visibility - some visibility settings may restrict updates
    visibility = getattr(image, 'visibility', None)
    if visibility == 'public':
        print_verbose(f"Image has public visibility - ensure you have appropriate permissions", verbose)

    return len(warnings) == 0, warnings


def sync_properties(conn, dest_image, source_props, dest_props, dry_run=False, verbose=False):
    """
    Sync properties from source to destination

    Returns: True on success, False on failure
    """
    # Merge properties: start with dest, overlay source
    merged_props = dest_props.copy()
    merged_props.update(source_props)

    if dry_run:
        print_dry_run("Would update image properties")
        return True

    try:
        print_verbose("Updating image properties...", verbose)

        # Log what we're updating
        for key, value in source_props.items():
            if key not in dest_props or dest_props[key] != value:
                print_verbose(f"  Setting {key} = {value}", verbose)

        # Use update_image_properties instead of update_image
        # This is the proper method for metadata-only updates and avoids 409 conflicts
        conn.image.update_image_properties(dest_image, **source_props)

        return True

    except Exception as e:
        error_msg = str(e)
        print_error(f"Failed to sync properties: {e}")

        # Provide helpful hints based on error type
        if "409" in error_msg or "Conflict" in error_msg:
            print_error("This is typically caused by:")
            print_error("  - Image is in a non-active state (queued, saving, uploading)")
            print_error("  - Image has protected=True flag set")
            print_error("  - Concurrent modification in progress")
            print_error(f"  - Image status: {getattr(dest_image, 'status', 'unknown')}")
            print_error(f"  - Image protected: {getattr(dest_image, 'protected', 'unknown')}")
        elif "403" in error_msg or "Forbidden" in error_msg:
            print_error("Permission denied - check if you have rights to modify this image")

        return False


def main():
    parser = argparse.ArgumentParser(
        description='Sync metadata properties between OpenStack images',
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Examples:
  # Sync metadata from template to target image
  %(prog)s windows11.iso windows11-jan2026

  # Preview changes without applying
  %(prog)s windows11.iso windows11-jan2026 --dry-run

  # Auto-confirm changes (no prompts)
  %(prog)s windows11.iso windows11-jan2026 --yes

  # Exclude specific properties
  %(prog)s windows11.iso windows11-jan2026 --exclude-property custom_field

Environment Variables:
  Requires standard OpenStack environment variables:
    OS_AUTH_URL, OS_PROJECT_NAME, OS_USERNAME, OS_PASSWORD, etc.
        """
    )

    # Positional arguments
    parser.add_argument('source', metavar='SOURCE',
                        help='Source image name or ID (template)')
    parser.add_argument('dest', metavar='DEST',
                        help='Destination image name or ID (target to update)')

    # Options
    parser.add_argument('--exclude-property', action='append', dest='exclude_props',
                        metavar='PROP', default=[],
                        help='Additional property to exclude from sync (can be repeated)')
    parser.add_argument('--no-show-json', action='store_true',
                        help='Suppress JSON output, show only summary')
    parser.add_argument('-y', '--yes', action='store_true',
                        help='Auto-confirm changes without prompting')
    parser.add_argument('--dry-run', action='store_true',
                        help='Show what would be done without making changes')
    parser.add_argument('-v', '--verbose', action='store_true',
                        help='Show detailed progress information')

    args = parser.parse_args()

    # Connect to OpenStack
    try:
        print_verbose("Connecting to OpenStack...", args.verbose)
        conn = openstack.connect()
        print_verbose(f"Connected to cloud: {conn.config.name}", args.verbose)
    except Exception as e:
        print_error(f"Failed to connect to OpenStack: {e}")
        print_error("Make sure OS_* environment variables are set correctly")
        return 1

    # Fetch source image
    source_image, source_all_props = fetch_image_details(conn, args.source, args.verbose)
    if not source_image:
        print_error(f"Source image '{args.source}' not found")
        return 1

    print_success(f"Found source image: {source_image.name} (ID: {source_image.id})")

    # Fetch destination image
    dest_image, dest_all_props = fetch_image_details(conn, args.dest, args.verbose)
    if not dest_image:
        print_error(f"Destination image '{args.dest}' not found")
        return 1

    print_success(f"Found destination image: {dest_image.name} (ID: {dest_image.id})")

    # Validate destination image before proceeding
    is_valid, validation_warnings = validate_image_for_sync(dest_image, args.verbose)
    if validation_warnings:
        for warning in validation_warnings:
            print_warning(warning)
        if not is_valid and not args.yes:
            try:
                response = input("\nValidation warnings found. Continue anyway? [y/N]: ").strip().lower()
                if response not in ['y', 'yes']:
                    print("Sync cancelled")
                    return 0
            except (EOFError, KeyboardInterrupt):
                print("\nCancelled by user")
                return 0

    # Filter to syncable properties only
    additional_exclude = set(args.exclude_props)
    source_props = filter_syncable_properties(source_all_props, additional_exclude)
    dest_props = filter_syncable_properties(dest_all_props, additional_exclude)

    print_verbose(f"Source has {len(source_props)} syncable properties", args.verbose)
    print_verbose(f"Destination has {len(dest_props)} syncable properties", args.verbose)

    # Show JSON blobs unless suppressed
    if not args.no_show_json:
        print_json_section("Source Image Properties", source_props)
        print_json_section("Destination Image Properties (BEFORE)", dest_props)

    # Compare properties
    comparison = compare_properties(source_props, dest_props)

    # Show diff
    has_changes = show_property_diff(comparison)

    if not has_changes:
        print_success("Images already have matching properties - nothing to do!")
        return 0

    # Dry run mode
    if args.dry_run:
        if not args.no_show_json:
            merged = dest_props.copy()
            merged.update(source_props)
            print_json_section("Destination Image Properties (AFTER - DRY RUN)", merged)
        print_success("Dry run completed - no changes made")
        return 0

    # Confirm changes unless --yes
    if not args.yes:
        if not confirm_changes(comparison):
            print("Sync cancelled")
            return 0
    else:
        print_verbose("Auto-confirming changes (--yes flag)", args.verbose)

    # Perform sync
    print_verbose("\nSyncing properties...", args.verbose)
    if not sync_properties(conn, dest_image, source_props, dest_props, args.dry_run, args.verbose):
        return 1

    print_success("Properties synced successfully!")

    # Show after state
    if not args.no_show_json:
        # Fetch updated destination to show actual result
        _, dest_updated_all_props = fetch_image_details(conn, args.dest, args.verbose)
        dest_updated_props = filter_syncable_properties(dest_updated_all_props, additional_exclude)
        print_json_section("Destination Image Properties (AFTER)", dest_updated_props)

    return 0


if __name__ == '__main__':
    sys.exit(main())
