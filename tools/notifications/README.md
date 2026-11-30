# Owner handoff notifications

Optional **Linux laptop coordinator** tool, requested by the owner. Not part of the Pi
bundle, capture service, installer, website or USB workflow. No dependencies,
background watcher, terminal scraping, password handling or SMS account.

The owner subscribes in the ntfy phone app to an unguessable topic generated
locally. Keep its name private: free anonymous topics use possession of the name,
not an account access policy. The config lives outside Git at
`~/.config/cloudstick/owner-notifications.json`, owned by the operator, mode0600:
schema1, enabled boolean, phone_confirmed boolean and a `cloudstick-input-` topic with32random URL-safe
characters. Do not put an actual topic, phone number or credentials in the repo.

After the owner subscribes, enable the config and run:

```sh
python3 tools/notifications/notify_owner.py test
python3 tools/notifications/notify_owner.py terminal-input
python3 tools/notifications/notify_owner.py decision-needed
python3 tools/notifications/notify_owner.py progress-pi-verified
python3 tools/notifications/notify_owner.py progress-review
python3 tools/notifications/notify_owner.py progress-cloud-verified
```

Only fixed generic messages are accepted; no file names, terminal output,
passwords, URLs, tokens or arbitrary caller text are included. HTTP redirects are
refused. The documented CLI enforces one10second deadline in a separate worker
process across configuration/DNS/connect/response handling; timeout kills and
reaps that worker before the handoff continues. The internal transport has an
operation-level timeout too. There is no automatic retry that could duplicate alerts. ntfy acceptance does not prove phone delivery; confirm the test
with the owner before setting phone_confirmed true. Non-test handoff alerts refuse
to send until this is confirmed. Default hosted caching/phone-delivery behavior applies; messages
contain only generic handoff text. See [ntfy publishing](https://docs.ntfy.sh/publish/)
and [phone setup](https://docs.ntfy.sh/subscribe/phone/).

The active coordinator invokes it once for a new handoff before asking for input
in chat. At the owner's request it also sends one short normal-priority update
for a completed milestone or meaningful review checkpoint, only after verifying
the corresponding evidence; input requests use high priority. Keep prior sent
events/checkpoints in the existing private progress record to avoid duplicate
updates after recovery. There is no fixed timer or stream of terminal messages.
It does not detect prompts independently and cannot promise alerts when
the coordinator/laptop or network is offline. Notification failure never changes
Pi privileges or blocks independent safe work; use the normal chat handoff.
Do not install a daemon or widen terminal access to make notifications work.

Tests (synthetic only, no HTTP):
`python3 -m unittest discover -s tools/notifications -p 'test_*.py'`.
