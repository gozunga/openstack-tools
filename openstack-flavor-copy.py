#!/usr/bin/env python3
"""
OpenStack Flavor Copy Tool

This tool copies OpenStack flavors with optional size modifications and metadata synchronization.
It preserves all extra specs (hardware specifications, scheduling hints, etc.) while allowing
you to modify the CPU, RAM, and disk sizes.
"""

import sys
import argparse
import openstack
from openstack.exceptions import OpenStackCloudException, ResourceNotFound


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


def print_dry_run(message):
    """Print dry-run action"""
    print(f"[DRY RUN] {message}")


def fetch_flavor_details(conn, flavor_name_or_id, verbose=False):
    """
    Fetch complete flavor details including extra specs

    Returns: (flavor_object, extra_specs_dict)
    """
    try:
        print_verbose(f"Looking up flavor: {flavor_name_or_id}", verbose)
        flavor = conn.compute.find_flavor(flavor_name_or_id)

        if not flavor:
            return None, None

        print_verbose(f"Found flavor: {flavor.name} (ID: {flavor.id})", verbose)

        # Get extra specs - they're already in the flavor object
        extra_specs = flavor.extra_specs if hasattr(flavor, 'extra_specs') and flavor.extra_specs else {}

        print_verbose(f"Retrieved {len(extra_specs)} extra specs", verbose)

        return flavor, extra_specs

    except Exception as e:
        print_error(f"Failed to fetch flavor '{flavor_name_or_id}': {e}")
        return None, None


def get_flavor_project_access(conn, flavor, verbose=False):
    """
    Get list of projects that have access to a private flavor

    Returns: list of project IDs
    """
    try:
        if flavor.is_public:
            print_verbose("Flavor is public, no project access list needed", verbose)
            return []

        print_verbose(f"Fetching project access list for private flavor", verbose)
        access_list = conn.compute.get_flavor_access(flavor)

        # Extract project IDs from access list
        project_ids = []
        for access in access_list:
            if hasattr(access, 'tenant_id'):
                project_ids.append(access.tenant_id)
            elif isinstance(access, dict) and 'tenant_id' in access:
                project_ids.append(access['tenant_id'])

        print_verbose(f"Found {len(project_ids)} projects with access", verbose)
        return project_ids

    except Exception as e:
        print_verbose(f"Warning: Could not fetch project access list: {e}", verbose)
        return []


def flavors_have_matching_sizes(flavor1, flavor2):
    """
    Check if two flavors have matching size specifications
    """
    return (
        flavor1.vcpus == flavor2.vcpus and
        flavor1.ram == flavor2.ram and
        flavor1.disk == flavor2.disk and
        flavor1.ephemeral == flavor2.ephemeral and
        flavor1.swap == flavor2.swap
    )


def create_flavor(conn, name, vcpus, ram, disk, ephemeral, swap, rxtx_factor,
                  is_public, description, flavor_id, verbose=False):
    """
    Create a new flavor

    Returns: created flavor object or None on failure
    """
    try:
        print_verbose(f"Creating flavor '{name}' with:", verbose)
        print_verbose(f"  vCPUs: {vcpus}, RAM: {ram} MB, Disk: {disk} GB", verbose)
        print_verbose(f"  Ephemeral: {ephemeral} GB, Swap: {swap} MB", verbose)
        print_verbose(f"  RX/TX Factor: {rxtx_factor}, Public: {is_public}", verbose)

        flavor = conn.compute.create_flavor(
            name=name,
            vcpus=vcpus,
            ram=ram,
            disk=disk,
            ephemeral=ephemeral,
            swap=swap,
            rxtx_factor=rxtx_factor,
            is_public=is_public,
            description=description,
            flavorid=flavor_id if flavor_id else 'auto'
        )

        return flavor

    except Exception as e:
        print_error(f"Failed to create flavor: {e}")
        return None


def copy_extra_specs(conn, dest_flavor, extra_specs, verbose=False):
    """
    Copy all extra specs to destination flavor
    """
    if not extra_specs:
        print_verbose("No extra specs to copy", verbose)
        return True

    try:
        print_verbose(f"Copying {len(extra_specs)} extra specs:", verbose)
        for key, value in sorted(extra_specs.items()):
            print_verbose(f"  {key}: {value}", verbose)

        conn.compute.create_flavor_extra_specs(dest_flavor, extra_specs)
        return True

    except Exception as e:
        print_error(f"Failed to copy extra specs: {e}")
        return False


def copy_project_access(conn, dest_flavor, project_ids, verbose=False):
    """
    Copy project access list to destination flavor
    """
    if not project_ids:
        return True

    try:
        print_verbose(f"Granting access to {len(project_ids)} projects", verbose)

        for project_id in project_ids:
            print_verbose(f"  Granting access to project: {project_id}", verbose)
            conn.compute.flavor_add_tenant_access(dest_flavor, project_id)

        return True

    except Exception as e:
        print_error(f"Failed to copy project access: {e}")
        return False


def sync_metadata_only(conn, source_flavor, dest_flavor, extra_specs,
                       project_ids, args, verbose=False):
    """
    Sync only metadata (extra specs, description) to existing flavor
    """
    print_verbose("Syncing metadata to existing flavor", verbose)

    # Update extra specs
    if not args.dry_run:
        if not copy_extra_specs(conn, dest_flavor, extra_specs, verbose):
            return False
    else:
        print_dry_run(f"Would copy {len(extra_specs)} extra specs")

    # Update description if provided or different
    description_to_set = args.description if args.description else source_flavor.description
    if description_to_set and description_to_set != dest_flavor.description:
        if not args.dry_run:
            try:
                print_verbose(f"Updating description", verbose)
                conn.compute.update_flavor(dest_flavor, description=description_to_set)
            except Exception as e:
                print_error(f"Failed to update description: {e}")
                return False
        else:
            print_dry_run(f"Would update description: {description_to_set}")

    # Update visibility if specified
    # Note: args.public and args.private are booleans from action='store_true'
    # They are False (not None) when not specified, so we check if user explicitly requested a change
    if args.public or args.private:
        is_public = args.public  # If --public is True, use True; if --private is True, is_public should be False
        if is_public != dest_flavor.is_public:
            print_error("Cannot change flavor visibility after creation")
            print_error("You must delete and recreate the flavor to change visibility")
            return False

    # Copy project access for private flavors
    if not dest_flavor.is_public and project_ids:
        if not args.dry_run:
            if not copy_project_access(conn, dest_flavor, project_ids, verbose):
                return False
        else:
            print_dry_run(f"Would grant access to {len(project_ids)} projects")

    return True


def main():
    parser = argparse.ArgumentParser(
        description='Copy OpenStack flavor with optional size modifications and metadata sync',
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Examples:
  # Copy flavor with inherited sizes
  %(prog)s rs.medium2 rs.medium2-custom

  # Copy with modified sizes
  %(prog)s rs.medium2 rs.large-custom --vcpus 16 --ram 65536 --disk 800

  # Sync metadata only (dest must exist)
  %(prog)s rs.medium2 rs.medium2-custom --sync-metadata-only

  # Dry run to see what would happen
  %(prog)s rs.medium2 rs.large-custom --vcpus 16 --dry-run
        """
    )

    # Positional arguments
    parser.add_argument('source', metavar='SOURCE',
                        help='Source flavor name or ID')
    parser.add_argument('dest', metavar='DEST',
                        help='Destination flavor name or ID')

    # Size options
    size_group = parser.add_argument_group('size options (default: inherit from source)')
    size_group.add_argument('--vcpus', type=int, metavar='N',
                            help='Number of virtual CPUs')
    size_group.add_argument('--ram', type=int, metavar='MB',
                            help='Memory size in MB')
    size_group.add_argument('--disk', type=int, metavar='GB',
                            help='Root disk size in GB')
    size_group.add_argument('--ephemeral', type=int, metavar='GB',
                            help='Ephemeral disk size in GB')
    size_group.add_argument('--swap', type=int, metavar='MB',
                            help='Swap space in MB')
    size_group.add_argument('--rxtx-factor', type=float, metavar='F',
                            help='RX/TX factor (default: 1.0)')

    # Flavor options
    flavor_group = parser.add_argument_group('flavor options')
    visibility_group = flavor_group.add_mutually_exclusive_group()
    visibility_group.add_argument('--public', action='store_true',
                                  help='Make flavor public (default: inherit from source)')
    visibility_group.add_argument('--private', action='store_true',
                                  help='Make flavor private')
    flavor_group.add_argument('--description', metavar='DESC',
                              help='Flavor description (default: inherit from source)')
    flavor_group.add_argument('--id', dest='flavor_id', metavar='FLAVOR_ID',
                              help='Specify flavor ID (default: auto-generate UUID)')

    # Operation modes
    mode_group = parser.add_argument_group('operation modes')
    mode_group.add_argument('--sync-metadata-only', action='store_true',
                            help="Only update metadata/extra-specs (don't create/recreate)")
    mode_group.add_argument('--force-recreate', action='store_true',
                            help='Delete and recreate if dest exists with different sizes (WARNING: May affect existing VMs!)')
    mode_group.add_argument('--dry-run', action='store_true',
                            help='Show what would be done without making changes')
    mode_group.add_argument('-v', '--verbose', action='store_true',
                            help='Show detailed progress information')

    args = parser.parse_args()

    # Validate mutual exclusivity
    if args.sync_metadata_only and args.force_recreate:
        print_error("Cannot use --sync-metadata-only with --force-recreate")
        return 1

    # Connect to OpenStack
    try:
        print_verbose("Connecting to OpenStack...", args.verbose)
        conn = openstack.connect()
        print_verbose(f"Connected to cloud: {conn.config.name}", args.verbose)
    except Exception as e:
        print_error(f"Failed to connect to OpenStack: {e}")
        print_error("Make sure OS_* environment variables are set correctly")
        return 1

    # Fetch source flavor
    source_flavor, source_extra_specs = fetch_flavor_details(conn, args.source, args.verbose)
    if not source_flavor:
        print_error(f"Source flavor '{args.source}' not found")
        return 1

    print_success(f"Found source flavor: {source_flavor.name} "
                  f"({source_flavor.vcpus} vCPU, {source_flavor.ram} MB RAM, "
                  f"{source_flavor.disk} GB disk)")

    if source_extra_specs:
        print_success(f"Retrieved {len(source_extra_specs)} extra specs from source")

    # Get project access list for private flavors
    source_project_ids = []
    if not source_flavor.is_public:
        source_project_ids = get_flavor_project_access(conn, source_flavor, args.verbose)
        if source_project_ids:
            print_success(f"Source flavor has {len(source_project_ids)} project access entries")

    # Determine size parameters (override or inherit)
    vcpus = args.vcpus if args.vcpus is not None else source_flavor.vcpus
    ram = args.ram if args.ram is not None else source_flavor.ram
    disk = args.disk if args.disk is not None else source_flavor.disk
    ephemeral = args.ephemeral if args.ephemeral is not None else source_flavor.ephemeral
    swap = args.swap if args.swap is not None else source_flavor.swap
    rxtx_factor = args.rxtx_factor if args.rxtx_factor is not None else source_flavor.rxtx_factor

    # Determine visibility (override or inherit)
    if args.public:
        is_public = True
    elif args.private:
        is_public = False
    else:
        is_public = source_flavor.is_public

    # Determine description (override or inherit)
    description = args.description if args.description else source_flavor.description

    # Check if destination flavor exists
    dest_flavor, dest_extra_specs = fetch_flavor_details(conn, args.dest, args.verbose)

    if dest_flavor:
        print_success(f"Destination flavor already exists: {dest_flavor.name}")

        # Check if sizes match
        sizes_match = (
            vcpus == dest_flavor.vcpus and
            ram == dest_flavor.ram and
            disk == dest_flavor.disk and
            ephemeral == dest_flavor.ephemeral and
            swap == dest_flavor.swap
        )

        if not sizes_match:
            if args.sync_metadata_only:
                print_verbose("Sizes differ but --sync-metadata-only specified, continuing with metadata sync", args.verbose)
            elif args.force_recreate:
                print_error("--force-recreate is not yet implemented (safety feature)")
                print_error("To change sizes, manually delete the flavor first, then run this tool")
                return 1
            else:
                print_error("Destination flavor exists with different sizes:")
                print_error(f"  Current: {dest_flavor.vcpus} vCPU, {dest_flavor.ram} MB RAM, {dest_flavor.disk} GB disk")
                print_error(f"  Desired: {vcpus} vCPU, {ram} MB RAM, {disk} GB disk")
                print_error("")
                print_error("OpenStack does not allow changing flavor sizes after creation.")
                print_error("Options:")
                print_error("  1. Use --sync-metadata-only to only update extra specs")
                print_error("  2. Manually delete the flavor and run this tool again")
                print_error("  3. Use a different destination flavor name")
                return 1

        # Sync metadata to existing flavor
        if args.dry_run:
            print_dry_run(f"Would sync metadata to existing flavor: {dest_flavor.name}")
            print_dry_run(f"Would copy {len(source_extra_specs)} extra specs")
            if description != dest_flavor.description:
                print_dry_run(f"Would update description")
            if source_project_ids:
                print_dry_run(f"Would grant access to {len(source_project_ids)} projects")
            print_success("Dry run completed - no changes made")
            return 0
        else:
            if not sync_metadata_only(conn, source_flavor, dest_flavor, source_extra_specs,
                                     source_project_ids, args, args.verbose):
                return 1

            print_success(f"Metadata synced successfully to: {dest_flavor.name}")
            return 0

    # Create new flavor
    if args.sync_metadata_only:
        print_error("--sync-metadata-only specified but destination flavor does not exist")
        print_error("Remove --sync-metadata-only to create the flavor")
        return 1

    if args.dry_run:
        print_dry_run(f"Would create flavor: {args.dest}")
        print_dry_run(f"  vCPUs: {vcpus}, RAM: {ram} MB, Disk: {disk} GB")
        print_dry_run(f"  Ephemeral: {ephemeral} GB, Swap: {swap} MB")
        print_dry_run(f"  RX/TX Factor: {rxtx_factor}, Public: {is_public}")
        if description:
            print_dry_run(f"  Description: {description}")
        print_dry_run(f"Would copy {len(source_extra_specs)} extra specs:")
        for key in sorted(source_extra_specs.keys()):
            print_dry_run(f"    {key}")
        if source_project_ids:
            print_dry_run(f"Would grant access to {len(source_project_ids)} projects")
        print_success("Dry run completed - no changes made")
        return 0

    # Actually create the flavor
    print_verbose(f"Creating new flavor: {args.dest}", args.verbose)
    new_flavor = create_flavor(
        conn, args.dest, vcpus, ram, disk, ephemeral, swap, rxtx_factor,
        is_public, description, args.flavor_id, args.verbose
    )

    if not new_flavor:
        return 1

    print_success(f"Created flavor: {new_flavor.name} (ID: {new_flavor.id})")

    # Copy extra specs
    if source_extra_specs:
        print_verbose(f"Copying extra specs to new flavor", args.verbose)
        if not copy_extra_specs(conn, new_flavor, source_extra_specs, args.verbose):
            print_error("Flavor created but failed to copy extra specs")
            return 1
        print_success(f"Copied {len(source_extra_specs)} extra specs")

    # Copy project access for private flavors
    if not is_public and source_project_ids:
        print_verbose(f"Copying project access list", args.verbose)
        if not copy_project_access(conn, new_flavor, source_project_ids, args.verbose):
            print_error("Flavor created but failed to copy project access")
            return 1
        print_success(f"Granted access to {len(source_project_ids)} projects")

    print_success(f"Flavor copied successfully!")

    return 0


if __name__ == '__main__':
    sys.exit(main())
