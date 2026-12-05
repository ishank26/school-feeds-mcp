# School Feeds MCP

A local, read-only MCP server for email and calendar **exports** from Brightwheel and ParentSquare. It does not log in to either app, fetch calendars, scrape pages, or provide live sync. It is not affiliated with either vendor or Nous Research.

## Prepare the exports

1. Enable [Brightwheel Daily Report emails](https://help.mybrightwheel.com/en/articles/5243986-subscribe-for-daily-updates-on-your-child-s-activities) or [ParentSquare Instant or Digest email notifications](https://www.parentsquare.com/blog/2020-7-15-help-please-frequently-asked-parent-questions/). Save the messages you want to share as individual `.eml` files using your email client. Daily Report emails do not include the full Brightwheel inbox; ParentSquare notification emails are not a complete copy of your account.
2. If your program offers calendar subscriptions, add them to your calendar client (see [Brightwheel's calendar guide](https://help.mybrightwheel.com/en/articles/13911199-add-brightwheel-calendar-events-to-your-personal-calendar) or [a district's ParentSquare instructions](https://support.iusd.org/hc/en-us/articles/4882093086739-ParentSquare-for-Parents-Subscribe-to-ParentSquare-Calendar)). Export only the school calendar to a file named `events.ics`. Do not use the private subscription URL as a configuration value or a prompt.
3. Put the files in the **export directory**, not the Git checkout. The two source labels are chosen by you; the server does not authenticate the sender.

```text
<export directory>/
  brightwheel/
    report.eml
    events.ics
  parentsquare/
    notice.eml
    events.ics
```

Both sources are optional. Keep the export directory private (`chmod 700`) and share only data you're authorized to share with your model. Replace exports to refresh them.

## Install in Hermes

Requires Linux or macOS, [`uv`](https://docs.astral.sh/uv/getting-started/installation/) on the Hermes process's `PATH`, and Python 3.12–3.14 (uv can provision it). The standalone source uses a portable plugin (`plugin.json` and `mcp.json`):

```sh
hermes plugins install ishank26/school-feeds-mcp --no-enable
hermes plugins enable school-feeds-mcp
```

Start a new session or run `/reload mcp` so Hermes discovers the server and creates its profile-scoped `PLUGIN_DATA` directory. Under the **active profile's** `plugin-data/`, use the `agent-plugin-school-feeds-mcp-*` directory as the export directory. See [Hermes profiles](https://hermes-agent.nousresearch.com/docs/user-guide/profiles) for profile storage locations. Use a separate profile for sensitive data. For another MCP host, run `uv --no-config run --locked --script /absolute/path/to/server.py` over stdio and pass an absolute `PLUGIN_DATA` in the server's environment.

## Tools

- `list_notices(provider, limit=10, include_preview=false)` — subject and sent time, newest first. Optional plain-text previews are limited to 600 characters; no HTML-only previews or attachments.
- `list_events(provider, start, end, limit=15)` — event title, time, and all-day flag; start inclusive and end exclusive, up to 90 days. Uses the date in the event's own timezone. Recurring entries and exceptions are skipped, not expanded; use a calendar export with materialized occurrences if you need them.

The `provider` is `brightwheel` or `parentsquare`, `start` and `end` are ISO dates, and both tools return at most 25 items. Each source directory accepts at most 64 EML files (512 KiB each) and one `events.ics` file (2 MiB). Malformed or unhandled records are counted as `skipped`, and a capped result reports `truncated`. Results are marked as untrusted data.

## Security and disclosure

The server reads only the two source subdirectories and refuses symlinked exports and nonregular files. It does not write files, read a credential store, make network requests, or execute the contents of a message. The `uv` launcher may fetch the pinned dependencies and a Python interpreter during setup; it does not send export contents to a package registry. There is no telemetry or self-update. The Hermes model still sees the contents returned by a tool call, and transcript storage and model-provider privacy are governed by the Hermes and provider configuration. Links with common schemes in returned text are omitted on a best-effort basis; this is **not** a personal-data redaction tool.

## Development

Tests generate synthetic exports in a temporary directory and exercise the stdio protocol. No vendor account or network connection is used by the tests once dependencies are available.

```sh
uv venv --python 3.14 .venv
uv --no-config export --locked --script server.py --format requirements-txt --quiet \
  | uv --no-config pip sync --python .venv/bin/python /dev/stdin
.venv/bin/python -m unittest discover -s tests -v
hermes plugins validate --install-deps .
```
