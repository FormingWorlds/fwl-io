# Clean a data tree

Each new dataset version gets its own folder, and the old one stays on disk. This page shows how to remove versions that no installed manifest uses.

1. Check all environments that share the data root. A version that this environment no longer uses can still be essential to another one.
2. Stop all fetches and other changes to the tree on every host.
3. Run `fwl-io prune` and read the [plan](../Reference/cli.md#how-to-read-the-plan).
4. Look at the unknown files in the plan. The record of the fetch does not list them, so they can be your own. Move the ones you need out of the version folders. If one stays in a folder that you want to delete, prune deletes nothing unless you also pass `--include-unknown-files`, which deletes it too.
5. Run `fwl-io prune --delete` and confirm the list. This removes the superseded versions, that is, the old versions of datasets that are still in use. Add `--include-orphans` to also remove the versions of datasets that no installed manifest declares.

## Fetch locks on shared trees

Prune tries a shared, non-blocking lock on each lock file in read-only mode. It repeats the checks before each removal. The cost grows with both the number of lock files and the number of directories to remove.

A warning about write or search access means that a fetch by this user can proceed without a lock. This can happen when a lock file is read-only, the lock directory lacks write or search permission, or the data root is read-only and has no lock directory yet. The warning alone does not stop deletion.

A fetch can also proceed without a lock after a timeout or when locking is unavailable. On a filesystem without `flock`, remove stale files in `.fwl-io-locks` by hand only after all fetches stop. Use filelock 3.29.5 or later in every environment. With older versions, a process can hold a lock on a file whose name has disappeared.

Locks can be local to a host, for example on NFS with `nolock` or `local_lock=flock`, or Lustre with `localflock`. On Linux NFS the check can release the same process's fetch lock. Never run prune and fetch in the same process.

A fetch locks one file at a time, or an archive for the download and extraction. A local read needs no lock. Prune cannot detect a fetch between files or one that starts after the last check.

## Between confirmation and removal

Prune checks the installed manifests again. It removes only directories selected in both the confirmed plan and the new classification. A directory that disappeared is reported as gone. If a selected directory no longer qualifies or the list of unknown paths changes, prune keeps it and can still remove other approved directories.

Each directory must remain inside the root on the same filesystem. It must be a plain directory, separate from referenced versions and free of links into it from those versions, even through a chain of links. Prune rejects mount points but cannot detect a bind mount of the same filesystem inside a version.

Prune checks the stamp and files again, checks the locks and compares the directory and its parent by device and inode. It moves the directory into `.fwl-io-staging` under the data root. There it checks the directory identity and the unknown paths again before removal. If the checks fail, it tries to put the directory back. These checks cannot prevent a concurrent writer from changing the files after the last check.

If removal fails part way or prune cannot return the directory, the report gives its path in staging. Later plans report directories left there. Fetch leaves `prune-*` entries alone. Check each directory for files you need before you remove it by hand.
