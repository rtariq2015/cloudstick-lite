# Official Rclone Web download action

The patch applies to the upstream rclone-web 1.2.1 checkout at
`2940a168c45b366a9a41a2bab29dd4dfdfacb52d`. From that checkout, run
`git apply --check /absolute/path/to/protected-download.patch`, apply the same
patch with `git apply`, then run `npm ci --ignore-scripts` and `npm run build`.
The output is the upstream web application in `dist/` with its Download action
pointing at the protected Files route.

A file under `SavedCopies:History/<capture>/files/` uses a same-origin
`/files/History/…` link with each component encoded individually. Directory
downloads and downloads from other remotes are disabled. A deployment needs
an authenticated Files handler on that route and separate server-side controls
for the admin actions. The upstream GUI includes additional RC actions outside
the Download control. Keep raw RC off any public route. The deployed Pi still
uses its embedded upstream GUI.

The same patch also enables individual downloads on the exact `CatalogFiles:`
HTTP remote, under `Current/<original path>` and
`History/v<number>/<original path>`. These links use `/files/catalog/`.
`SavedCopies:` keeps its original URL and checks.

### Local synthetic GUI fixture

Build the patched checkout above. On Linux with Python 3.11+, run the following
from the repository root with the reviewed official AMD64 or ARM64 Rclone binary.

```sh
login_dir=$(mktemp -d)
python3 -B tools/rclone-lite/catalog_gui_fixture.py \
  --binary /absolute/path/to/pinned-rclone \
  --dist /absolute/path/to/patched-checkout/dist \
  --handoff "$login_dir/login.json"
```

Use a fresh local browser profile. At `http://127.0.0.1:18765/login` use
the private handoff's `user` and `files_password` for browser Basic auth.
Enter `rc_url`, `user`, and the separate `rc_password` in the official GUI
login. The latter is an owner credential for a genuine native RC daemon on
127.0.0.1:18766. It grants administrative RC operations with the launching
user's OS access. Run only in a disposable unprivileged owner-controlled
environment. The Files origin has a third independent generated credential.
No RC calls are proxied by the Files handler. Both GUI credentials are
ephemeral. Keep the login file and browser profile private.

Open Remotes → CatalogFiles. Both `Current/Folder & notes/` and
`History/v2/Folder & notes/` contain `scan #1 [résumé].bin` with bytes
`synthetic second version\n`. The v1 folder contains the same filename
with bytes `synthetic first version\n` (both end in one LF). Stop the
foreground fixture with Ctrl-C or allow ten minutes for expiry. Normal
teardown stops RC, closes both HTTP listeners and removes the private login
and synthetic data. Remove the empty login directory and disposable profile.
For a hardware qualification use an isolated service/process group with
external timeout and checked group cleanup to cover abrupt launcher loss.

The fixture builds a real inventory database and feeds its held complete
generation to the adapter. It selects only its own preopened synthetic
descriptors. The production-facing adapter takes an already qualified snapshot,
filters it against the eligible historical listing, and reselects the descriptor
on download. The existing transfer limit is 50 MiB. This fixture has no live
mode. A live handoff needs independently qualified inventory.db and SQLite
companions, retained/catalog/cutoff namespace provenance and an authorized
reader-facing Files route. The fixture does not change the installed GUI,
publication tree or backup configuration.
