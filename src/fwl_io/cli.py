"""Command-line interface for ``fwl-io``: sync, list, fetch, path, check, cache, relocate,
prune, mirror, mirror-publish, check-mirrors.

Failures from the package's own error types exit with status 1 and a
one-line message on stderr instead of a traceback.
"""

from __future__ import annotations

import argparse
import os
import shlex
import sys

from fwl_io import __version__
from fwl_io.paths import require_online

DEFAULT_DATAVERSE_URL = 'https://dataverse.nl'
NETWORK_COMMANDS = frozenset(
    {
        'sync',
        'mirror',
        'mirror-publish',
        'mirror-sync',
        'mirror-pin',
        'check-mirrors',
        'mirror-status',
        'latest',
    }
)


def _cmd_sync(args: argparse.Namespace) -> int:
    from fwl_io.sync import ZENODO_API, sync_manifest

    for registry in sync_manifest(args.manifest, api_base=args.api_base or ZENODO_API):
        print(f'wrote {registry}')
    return 0


def _cmd_list(args: argparse.Namespace) -> int:
    from fwl_io.manifest import _discover_all

    discovery = _discover_all()
    found, errors = discovery.found, discovery.errors
    for provider, datasets in sorted(found.items()):
        print(f'[{provider}]')
        for ds in datasets:
            consumers = ', '.join(ds.required_by) or '-'
            registry_note = (
                '' if ds.registry_path and ds.registry_path.is_file() else '  [NO REGISTRY]'
            )
            print(f'  {ds.key:50s} required_by: {consumers}{registry_note}')
            # A name is a single-line label; drop control characters so a manifest
            # cannot inject extra lines, then skip the line when there is nothing
            # left to show or it collapses to the key already printed above.
            label = ''.join(c for c in ds.name if c.isprintable()).strip()
            if label and label != ds.key:
                print(f'    {label}')
    for provider, error in sorted(errors.items()):
        print(f'[{provider}] {error.verdict}: {error.message}', file=sys.stderr)
    return 1 if errors else 0


def _resolve_progress(requested: bool | None) -> bool:
    """Resolve the fetch progress-bar setting, degrading if no bar can be drawn.

    ``requested`` is the parsed ``--progress`` / ``--no-progress`` flag; ``None``
    means auto, on when stderr is a terminal. When a bar is wanted but cannot be
    drawn, return ``False`` so the download still runs without one. The note
    naming the fix prints only when tqdm is the missing piece and ``--progress``
    was asked for explicitly, so an auto-mode fetch on a terminal degrades
    without a message, and never when there is no stderr, since ``print`` would
    then fall back to stdout. Auto mode treats a missing, non-callable, or
    raising ``stderr.isatty`` as "not a terminal" so resolving the default never
    aborts the fetch.
    """
    if requested is None:
        isatty = getattr(sys.stderr, 'isatty', None)
        try:
            on = bool(isatty()) if callable(isatty) else False
        except Exception:
            on = False
    else:
        on = requested
    if not on:
        return False
    from fwl_io.fetch import _progressbar_unavailable

    reason = _progressbar_unavailable()
    if reason is not None:
        if requested and reason == 'tqdm' and sys.stderr is not None:
            from fwl_io.manifest import _TQDM_HINT

            print(_TQDM_HINT, file=sys.stderr)
        return False
    return True


def _cmd_fetch(args: argparse.Namespace) -> int:
    from fwl_io.manifest import fetch_for, fetcher_for_key

    progress = _resolve_progress(args.progress)
    if args.key is not None:
        fetcher = fetcher_for_key(args.key, args.data_root, progress)
        paths = fetcher.fetch_all()
        if not fetcher.is_fetched():
            raise RuntimeError(
                f'{args.key}: the files are in {fetcher.target_dir}, but its stamp could not be '
                'written, so fwl-io path cannot confirm them; check that the directory is writable'
            )
        print(f'{args.key}: {len(paths)} file(s)')
        return 0
    fetched = fetch_for(args.model, data_root=args.data_root, progress=progress)
    if not fetched:
        print(f'no datasets declare required_by = {args.model!r}', file=sys.stderr)
        return 1
    for key, paths in sorted(fetched.items()):
        print(f'{key}: {len(paths)} file(s)')
    return 0


def _cmd_path(args: argparse.Namespace) -> int:
    from fwl_io.manifest import fetcher_for_key
    from fwl_io.paths import existing_data_root

    root = existing_data_root(args.data_root)
    fetcher = fetcher_for_key(args.key, root)
    if not fetcher.is_fetched():
        same_root = '' if args.data_root is None else f' --data-root {shlex.quote(str(root))}'
        print(
            f'fwl-io: {args.key} is not fetched in {fetcher.target_dir}; '
            f'run: fwl-io fetch --key {args.key}{same_root}',
            file=sys.stderr,
        )
        return 1
    print(fetcher.target_dir)
    return 0


def _cmd_check(args: argparse.Namespace) -> int:
    from fwl_io.check import check_for

    report = check_for(args.model, data_root=args.data_root)
    if not (report.datasets or report.manifest_errors or report.dataset_errors):
        print(f'no datasets declare required_by = {args.model!r}', file=sys.stderr)
        return 1
    # The summary goes to stdout whatever the verdict: a caller running this to
    # find out what is wrong needs the detail, not just the exit code.
    print(report.summary())
    return 0 if report.ok else 1


def _select(args: argparse.Namespace) -> list:
    from fwl_io.cache import select_datasets

    return select_datasets(args.provider or (), args.key or ())


def _cmd_cache_key(args: argparse.Namespace) -> int:
    from fwl_io.cache import cache_key

    result = cache_key(_select(args), args.prefix)
    print(f'Cache key: {result.key}', file=sys.stderr)
    if result.unversioned:
        print(
            f'no restore-keys: {", ".join(result.unversioned)} has no version folder, so a '
            'prefix restore could leave the files of an older pin in place',
            file=sys.stderr,
        )
    lines = f'key={result.key}\nrestore-keys={result.restore_keys}\n'
    output = os.environ.get('GITHUB_OUTPUT')
    if output:
        with open(output, 'a', encoding='utf-8') as handle:
            handle.write(lines)
    else:
        print(lines, end='')
    return 0


def _cmd_cache_fetch(args: argparse.Namespace) -> int:
    from fwl_io.manifest import _fetcher_of

    for ds in _select(args):
        fetcher = _fetcher_of(ds, args.data_root)
        fetcher.fetch_all()
        print(f'{fetcher.rel_dir}: fetched')
    return 0


def _cmd_cache_check(args: argparse.Namespace) -> int:
    from fwl_io.check import check_dataset
    from fwl_io.manifest import _fetcher_of
    from fwl_io.paths import existing_data_root

    root = existing_data_root(args.data_root)
    faulty = False
    for ds in _select(args):
        fetcher = _fetcher_of(ds, root)
        result = check_dataset(fetcher, key=ds.key)
        state = 'faulty' if result.faults else 'ok' if result.verifiable else 'present'
        found = len(result.files) - len(result.faults)
        print(f'{fetcher.rel_dir}: {found}/{len(result.files)} files {state}')
        faulty = faulty or bool(result.faults)
    if faulty:
        print(
            'The data tree does not match its cache key. If it was restored on an exact-key '
            'hit, delete that cache entry: an exact hit is never saved again.',
            file=sys.stderr,
        )
    return 1 if faulty else 0


def _cmd_relocate(args: argparse.Namespace) -> int:
    from fwl_io.relocate import relocate_all

    report = relocate_all(data_root=args.data_root, dry_run=args.dry_run)
    print(report.summary())
    # Matches the summary: an unread manifest may be the one declaring the
    # tree still sitting there, so it cannot exit as a clean run either.
    return 0 if report.ok else 1


def _cmd_prune(args: argparse.Namespace) -> int:
    from fwl_io.prune import (
        SHARED_TREE_WARNING,
        _delete_unsupported,
        apply_prune,
        human_bytes,
        plan_prune,
    )

    plan = plan_prune(data_root=args.data_root)
    print(plan.summary())
    refusal = plan.deletion_refusal(
        include_orphans=args.include_orphans,
        include_unknown_files=args.include_unknown_files,
        allow_empty_reference_set=args.allow_empty_reference_set,
    )
    refusal = _delete_unsupported() or refusal
    targets = list(plan.superseded) + (list(plan.orphaned) if args.include_orphans else [])
    if not args.delete:
        advice = refusal or (
            'pass --delete to remove the selected versions' if targets else 'nothing to prune'
        )
        print(f'dry run: nothing was deleted; {advice}')
        return 0 if plan.ok else 1
    if refusal is not None:
        print(f'fwl-io: not deleting anything, {refusal}', file=sys.stderr)
        return 1
    if not targets:
        print('nothing to prune')
        return 0
    total = sum(c.size for c in targets)
    print(f'\nabout to delete {len(targets)} version directory(ies), {human_bytes(total)}:')
    for c in sorted(targets, key=lambda c: c.rel):
        print(c.summary())
    print(f'\n{SHARED_TREE_WARNING}\n')
    if not args.yes:
        try:
            reply = input('type "yes" to delete these directories: ')
        except EOFError:
            reply = ''
        if reply.strip() != 'yes':
            print('aborted; nothing was deleted')
            return 1
    result = apply_prune(
        plan,
        data_root=args.data_root,
        include_orphans=args.include_orphans,
        include_unknown_files=args.include_unknown_files,
        allow_empty_reference_set=args.allow_empty_reference_set,
    )
    print(result.summary())
    return 0 if result.ok else 1


def _cmd_mirror(args: argparse.Namespace) -> int:
    from fwl_io.mirror import mirror_to_dataverse

    token = os.environ.get('DATAVERSE_TOKEN', '')
    if not token and not args.dry_run:
        print('fwl-io: set DATAVERSE_TOKEN to mirror (or pass --dry-run)', file=sys.stderr)
        return 1
    persistent_id = mirror_to_dataverse(
        args.zenodo_doi,
        dataverse_url=args.dataverse_url,
        collection=args.collection,
        token=token,
        contact_name=args.contact_name,
        contact_email=args.contact_email,
        subject=args.subject,
        publish=not args.no_publish and args.into is None,
        dry_run=args.dry_run,
        files=args.file or None,
        into=args.into,
        licence=args.licence,
    )
    if persistent_id is None:
        print(f'dry run complete for {args.zenodo_doi} (no Dataverse changes)')
    elif args.into is not None or args.no_publish:
        done = 'completed' if args.into is not None else 'created'
        print(
            f'draft {persistent_id} {done}, not published; verify its files, then run '
            f'fwl-io mirror-publish {persistent_id}'
        )
    else:
        print(f'mirrored to {persistent_id}')
        print(f'add this to the manifest:  dataverse = "{persistent_id.removeprefix("doi:")}"')
    return 0


def _cmd_mirror_status(args: argparse.Namespace) -> int:
    from fwl_io.mirror_status import mirror_status

    report = mirror_status()
    print(report.summary())
    return report.exit_code


def _cmd_latest(args: argparse.Namespace) -> int:
    from fwl_io.mirror_status import latest_exit_code, newer_versions
    from fwl_io.pins import manifest_lines

    report = newer_versions(args.prefix)
    groups = (report.ok, report.stale, report.unreadable, report.gone, report.manifest_errors)
    if not any(groups):
        print(f'fwl-io: no dataset key starts with {args.prefix}', file=sys.stderr)
        return 1
    lines = manifest_lines(report.manifest_errors)
    lines += [f'STALE {key}: {why}' for key, why in sorted(report.stale.items())]
    lines += [f'GONE {key}: {why}' for key, why in sorted(report.gone.items())]
    lines += [f'UNREADABLE {key}: {why}' for key, why in sorted(report.unreadable.items())]
    lines.append(
        f'newest version pinned: {len(report.ok)}, '
        f'with a newer Zenodo version: {len(report.stale)}, '
        f'not checked (Zenodo could not be read): {len(report.unreadable) + len(report.gone)}'
    )
    print('\n'.join(lines))
    return latest_exit_code(report)


def _cmd_mirror_sync(args: argparse.Namespace) -> int:
    from fwl_io.mirror_sync import mirror_sync

    token = os.environ.get('DATAVERSE_TOKEN', '')
    if not token:
        print('fwl-io: set DATAVERSE_TOKEN to list and create drafts', file=sys.stderr)
        return 1
    lines, code = mirror_sync(
        args.collection,
        dataverse_url=args.dataverse_url,
        token=token,
        contact_name=args.contact_name,
        contact_email=args.contact_email,
        dry_run=args.dry_run,
    )
    print('\n'.join(lines))
    return code


def _cmd_mirror_pin(args: argparse.Namespace) -> int:
    from fwl_io.mirror_sync import mirror_pin

    lines, code = mirror_pin(args.persistent_id, manifest=args.manifest)
    print('\n'.join(lines))
    return code


def _cmd_check_mirrors(args: argparse.Namespace) -> int:
    import time
    from concurrent.futures import Future
    from threading import Lock, Thread

    from fwl_io.pins import _deadline, _installed_datasets, check_mirrors, manifest_lines

    # Load providers on the main thread so that Julia starts and exits on the same thread.
    datasets, errors = _installed_datasets()
    pending = dict.fromkeys(ds.key for ds in datasets if ds.dataverse)
    details = manifest_lines(errors)
    details.extend(f'unpinned {ds.key}' for ds in datasets if not ds.dataverse)
    result = Future()
    lock = Lock()

    def show(key, verdict, warning):
        """Flush the verdict before the next request."""
        with lock:
            if time.monotonic() >= end:
                raise TimeoutError
            print(' '.join(verdict.splitlines()), flush=True)
            del pending[key]
            if warning:
                details.append(f'WARNING {key}: {warning}')

    def check():
        """Keep a stalled connection from holding the command open."""
        _deadline.set(end)
        try:
            report = check_mirrors(args.dataverse_url, datasets, progress=show)
            report.manifest_errors.update(errors)
            result.set_result(report)
        except BaseException as exc:
            result.set_exception(exc)

    end = time.monotonic() + args.timeout
    try:
        Thread(target=check, daemon=True).start()
        report = result.result(timeout=max(0, end - time.monotonic()))
    except TimeoutError:
        if time.monotonic() < end:
            raise
        with lock:
            if pending:
                print(f'check-mirrors timed out after {args.timeout} s', file=sys.stderr)
                for key in pending:
                    print(f'UNCHECKED {key}')
                for line in details:
                    print(line)
                return 124
        # Every pin has a verdict, so the worker sends no more requests.
        report = result.result()
    finally:
        end = 0  # A worker that outlives an interrupt prints no further verdict.
    print(report.summary(include_pins=False))
    return report.exit_code


def _cmd_mirror_publish(args: argparse.Namespace) -> int:
    from fwl_io.mirror import publish_existing_dataverse_draft

    token = os.environ.get('DATAVERSE_TOKEN', '')
    if not token:
        print('fwl-io: set DATAVERSE_TOKEN to publish', file=sys.stderr)
        return 1
    publish_existing_dataverse_draft(
        args.persistent_id,
        dataverse_url=args.dataverse_url,
        token=token,
        version_type=args.version_type,
    )
    print(f'published {args.persistent_id}')
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog='fwl-io',
        description='Manifest-driven data management for the PROTEUS ecosystem.',
    )
    parser.add_argument('--version', action='version', version=f'fwl-io {__version__}')
    sub = parser.add_subparsers(dest='command', required=True)

    p_sync = sub.add_parser('sync', help='regenerate committed registries from the Zenodo API')
    p_sync.add_argument('manifest', help='path to a manifest.toml')
    p_sync.add_argument('--api-base', default=None, help=argparse.SUPPRESS)
    p_sync.set_defaults(func=_cmd_sync)

    p_list = sub.add_parser('list', help='list datasets from all installed manifests')
    p_list.set_defaults(func=_cmd_list)

    p_fetch = sub.add_parser(
        'fetch', help='fetch every dataset a model requires, or one dataset with --key'
    )
    target = p_fetch.add_mutually_exclusive_group(required=True)
    target.add_argument('model', nargs='?', help='model name matched against required_by')
    target.add_argument('--key', help='dotted key of one dataset to fetch')
    p_fetch.add_argument('--data-root', default=None, help='override the FWL_DATA root')
    p_fetch.add_argument(
        '--progress',
        action=argparse.BooleanOptionalAction,
        default=None,
        help='show a download progress bar (default: on when stderr is a terminal); needs tqdm',
    )
    p_fetch.set_defaults(func=_cmd_fetch)

    p_path = sub.add_parser(
        'path', help='print the version directory of a fetched dataset (exit 1 if not fetched)'
    )
    p_path.add_argument('key', help='dotted key of the dataset')
    p_path.add_argument('--data-root', default=None, help='override the FWL_DATA root')
    p_path.set_defaults(func=_cmd_path)

    p_check = sub.add_parser(
        'check',
        help='report whether a model has its data, without downloading (hashes what it can)',
    )
    p_check.add_argument('model', help='model name matched against required_by')
    p_check.add_argument('--data-root', default=None, help='override the FWL_DATA root')
    p_check.set_defaults(func=_cmd_check)

    p_cache = sub.add_parser(
        'cache', help='key, fetch and check the data tree an actions/cache entry holds'
    )
    cache_sub = p_cache.add_subparsers(dest='cache_command', required=True)
    selection = argparse.ArgumentParser(add_help=False)
    selection.add_argument(
        '--provider', action='append', help='all datasets of an installed manifest provider'
    )
    selection.add_argument('--key', action='append', help='one dataset by its dotted key')
    p_cache_key = cache_sub.add_parser(
        'key', parents=[selection], help='print key= and restore-keys= for GITHUB_OUTPUT'
    )
    p_cache_key.add_argument('--prefix', required=True, help='leading part of the key')
    p_cache_key.set_defaults(func=_cmd_cache_key)
    for name, func, text in (
        ('fetch', _cmd_cache_fetch, 'fetch every selected dataset'),
        ('check', _cmd_cache_check, 'check every selected dataset without downloading'),
    ):
        p_cache_cmd = cache_sub.add_parser(name, parents=[selection], help=text)
        p_cache_cmd.add_argument('--data-root', default=None, help='override the FWL_DATA root')
        p_cache_cmd.set_defaults(func=func)

    p_relocate = sub.add_parser(
        'relocate', help='move data left by the previous layout into the current one'
    )
    p_relocate.add_argument('--data-root', default=None, help='override the FWL_DATA root')
    p_relocate.add_argument(
        '--dry-run', action='store_true', help='report what would move without moving it'
    )
    p_relocate.set_defaults(func=_cmd_relocate)

    p_prune = sub.add_parser(
        'prune', help='remove versioned dataset directories no installed manifest references'
    )
    p_prune.add_argument('--data-root', default=None, help='override the FWL_DATA root')
    p_prune.add_argument(
        '--delete', action='store_true', help='remove the directories (default is a dry run)'
    )
    p_prune.add_argument(
        '--include-orphans',
        action='store_true',
        help='also remove directories under a subdir no installed manifest knows',
    )
    p_prune.add_argument(
        '--include-unknown-files',
        action='store_true',
        help='allow deletion of files outside the dataset stamp inventory',
    )
    p_prune.add_argument(
        '--yes', action='store_true', help='skip the interactive confirmation (for scripts)'
    )
    p_prune.add_argument(
        '--allow-empty-reference-set',
        action='store_true',
        help=(
            'permit --include-orphans to delete even when no installed manifest '
            'declares any dataset'
        ),
    )
    p_prune.set_defaults(func=_cmd_prune)

    p_mirror = sub.add_parser('mirror', help='mirror a Zenodo deposit to a Dataverse collection')
    p_mirror.add_argument('zenodo_doi', help='Zenodo version DOI to mirror')
    p_mirror.add_argument('--collection', required=True, help='target Dataverse collection alias')
    p_mirror.add_argument(
        '--dataverse-url', default=DEFAULT_DATAVERSE_URL, help='Dataverse base URL'
    )
    p_mirror.add_argument('--contact-name', default='PROTEUS Framework', help='dataset contact')
    p_mirror.add_argument(
        '--contact-email',
        default='',
        help='dataset contact email (required to create; only --dry-run is exempt)',
    )
    p_mirror.add_argument(
        '--subject',
        default='Astronomy and Astrophysics',
        help='Dataverse citation subject (the server rejects a value outside its vocabulary)',
    )
    p_mirror.add_argument(
        '--file',
        action='append',
        metavar='NAME',
        help='mirror only this file of the record (repeatable); match the dataset "files" list',
    )
    p_mirror.add_argument('--no-publish', action='store_true', help='create a draft only')
    p_mirror.add_argument(
        '--licence',
        metavar='NAME',
        help='Dataverse license for a new draft in place of the Zenodo one (author-approved; '
        'needs --no-publish)',
    )
    p_mirror.add_argument(
        '--into',
        metavar='PERSISTENT_ID',
        help='complete this existing draft of the record instead of creating one (never publishes)',
    )
    p_mirror.add_argument(
        '--dry-run', action='store_true', help='download and map metadata only; no Dataverse writes'
    )
    p_mirror.set_defaults(func=_cmd_mirror)

    p_mirror_publish = sub.add_parser(
        'mirror-publish', help='publish an existing Dataverse draft (never creates a dataset)'
    )
    p_mirror_publish.add_argument('persistent_id', help='persistent id (DOI) of the draft')
    p_mirror_publish.add_argument(
        '--dataverse-url', default=DEFAULT_DATAVERSE_URL, help='Dataverse base URL'
    )
    p_mirror_publish.add_argument(
        '--version-type',
        default='major',
        help="Dataverse publish version bump: 'major' or 'minor'",
    )
    p_mirror_publish.set_defaults(func=_cmd_mirror_publish)

    p_mirror_sync = sub.add_parser(
        'mirror-sync',
        help='create one draft mirror for a record that has none (never publishes)',
    )
    p_mirror_sync.add_argument('--collection', required=True, help='Dataverse collection alias')
    p_mirror_sync.add_argument(
        '--dataverse-url', default=DEFAULT_DATAVERSE_URL, help='Dataverse base URL'
    )
    p_mirror_sync.add_argument(
        '--contact-name', default='PROTEUS Framework', help='dataset contact'
    )
    p_mirror_sync.add_argument(
        '--contact-email',
        default='',
        help='dataset contact email; a run that creates a draft needs it',
    )
    p_mirror_sync.add_argument(
        '--dry-run', action='store_true', help='say which draft a run would create; no write'
    )
    p_mirror_sync.set_defaults(func=_cmd_mirror_sync)

    p_mirror_pin = sub.add_parser(
        'mirror-pin', help='write the pin of a published mirror into the shared manifest'
    )
    p_mirror_pin.add_argument('persistent_id', help='persistent id (DOI) of the published mirror')
    p_mirror_pin.add_argument(
        '--manifest', default=None, help='manifest file to edit (default: the shared manifest)'
    )
    p_mirror_pin.set_defaults(func=_cmd_mirror_pin)

    p_check_mirrors = sub.add_parser(
        'check-mirrors',
        help='check that every pinned Dataverse mirror serves its registry; list unpinned datasets '
        '(exit 1 wrong pin, 3 a pin could not be read, 4 no pin could be read, 124 timeout)',
    )
    p_check_mirrors.add_argument(
        '--dataverse-url',
        default=None,
        help='Dataverse base URL for every pin (default: the server of each pin DOI)',
    )
    p_check_mirrors.add_argument(
        '--timeout',
        type=int,
        default=1800,
        metavar='SECONDS',
        help='total time for all pins (default 1800 s, exit 124 on timeout)',
    )
    p_check_mirrors.set_defaults(func=_cmd_check_mirrors)

    p_mirror_status = sub.add_parser(
        'mirror-status',
        help='list datasets without a Dataverse pin or with a newer Zenodo version '
        '(exit 5 when one needs work, 3 when Zenodo could not be read)',
    )
    p_mirror_status.set_defaults(func=_cmd_mirror_status)

    p_latest = sub.add_parser(
        'latest',
        help='check that each pinned Zenodo record is its newest version, one API call per '
        'record (exit 5 when a newer version exists, 4 when a record is gone or none could be '
        'read, 3 when a record could not be read for now)',
    )
    p_latest.add_argument(
        '--prefix', default='', help='check only datasets whose key starts with this'
    )
    p_latest.set_defaults(func=_cmd_latest)

    args = parser.parse_args(argv)
    if args.command == 'check-mirrors' and not 0 < args.timeout <= 2**31 - 1:
        parser.error('--timeout must be a positive number of seconds up to 2147483647')
    try:
        if args.command in NETWORK_COMMANDS:
            require_online(f'the {args.command} command')
        return args.func(args)
    except Exception as exc:  # noqa: BLE001 -- CLI boundary: message, not traceback
        print(f'fwl-io: {exc}', file=sys.stderr)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
