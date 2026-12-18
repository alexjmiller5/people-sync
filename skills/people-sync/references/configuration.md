# Configuration the operator supplies

Environment variables, all optional except where a command needs them:

| Variable | Used by | Meaning |
|---|---|---|
| `SOMA_HUB_URL`, `SOMA_HUB_TOKEN` | captures, photos, scrape, list | the soma file service (scoped `files:*` grants for `profiles/`, `photos/records/`, `photos/people/`) |
| `PEOPLE_SYNC_CDP_ENDPOINT` | login, scrape, list | `host:port` of a Chrome DevTools endpoint to attach to (a dedicated-profile Chrome, no approval prompt) |
| `PEOPLE_SYNC_CDP_TARGET` | login, scrape, list | attach to one caller-owned tab and leave it open |
| `PEOPLE_SYNC_CDP_APPROVE_COMMAND` | attach on a real profile | a command that answers the browser's remote-debugging prompt |
| `PEOPLE_SYNC_CREDENTIAL_COMMAND`, `PEOPLE_SYNC_EMAIL_CODE_COMMAND`, `PEOPLE_SYNC_SMS_CODE_COMMAND` | `login` | commands that print a login's credentials / one-time codes; unset = `login` only verifies an existing session |
| `SOMA_COMM_HUB_TOKEN` | `comm import`, `comm refresh` only | the stream credential used instead of `SOMA_HUB_TOKEN`: exact append/read on the four `comm_*` streams; batch authorization must be available before narrowing. Refresh requires `SOMA_HUB_URL` and reads bounded `/records` pages, never archive SQL/replay. Unset = `SOMA_HUB_TOKEN`; refused appends stay in the outbox and failed reads use the local mirror |
| `PEOPLE_SYNC_ADDRESSBOOK_HOST` | `comm`, `port google` | ssh host whose macOS address book is also read (read-only, in memory) to resolve participants and read the cards to port; unset = this Mac's address book only |
| `XDG_STATE_HOME` | everything | private state root (`.../people-sync/`: capture cache, scrape counters, halt screenshots, the WhatsApp id map, `comm/comm.sqlite`) |

The home-manager module (`homeModules.default`) turns these into options and
installs this skill next to the CLI. Credentials reach the process through
the environment or those commands; the CLI never reads a secret store.
