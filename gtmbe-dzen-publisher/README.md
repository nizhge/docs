# GTMBE · Dzen Chromium publisher

A separate adapter for Dzen Studio, using the same content_id, approval_state and live_url conventions as the GTMBE content pipeline. Not an unofficial HTTP API. No browser stealth, CAPTCHA bypass, private API calls or exported authentication tokens.

**Status:** initial implementation; the production editor DOM has NOT been inspected in an authenticated session. The local computer disconnected during discovery. Config is deliberately incomplete, so publishing cannot start until the UI is calibrated and tested. No article has been published.

## Local setup (macOS/Linux)

    cd gtmbe-dzen-publisher
    python3 -m venv .venv
    source .venv/bin/activate
    pip install -r requirements.txt
    python -m playwright install chromium
    mkdir -p local
    cp config.example.json local/config.json
    cp article.example.json local/article.json

Run inspection in a dedicated headed browser:

    python publisher.py inspect

Log into the intended GTMBE channel manually, then press Enter in the terminal. This reads the structural DOM: buttons, file inputs, editable regions, IDs, test IDs and accessibility labels; it does not export session data. Capture each relevant stage in the same browser using the prompt. The inventory is saved under local/dom-inventory.json. The actual publishing dialog may have multiple stages — calibrate the selectors without confirming publication.

Fill local/config.json with observed, unique CSS selectors, exact home URL, unique draft-route pattern and verification date. Draft mode only needs draft controls. Separately calibrate the two-stage publication dialog, public-audience control and public article selectors before live mode. Set cover_stage to editor or publish_dialog based on the observed UI; configure preview controls only if there is an actual non-publishing preview. The channel selector must identify the intended author/channel in both Studio and editor. The draft_saved selector must identify a positive, durable save state. The published_link selector must be a link to the canonical article. The public body selector must identify only the article content (no dynamic recommendations or footer). Do not assume the example is a map of the live UI.

## Test then automate

    python -m unittest discover -s tests -v
    python publisher.py digest --article local/article.json
    python publisher.py draft --article local/article.json

The test suite includes a synthetic Chromium editor fixture with all network calls intercepted; success there does not prove compatibility with the live editor.

Draft mode is a real draft creation, not a public post. It checks channel identity, text parity, structural formatting, presence of a requested cover preview, and a positive save state. It reopens the saved draft URL and verifies durability before storing it in local/ledger.json. A dialog-stage cover is deferred until an approved publish attempt; it is not verified in draft mode. It does not click Publish. A single persistent profile and persistent ledger are mandatory for scheduled runs.

After inspecting the completed draft and approving the exact title, HTML and cover digest, set approval_state=approved and approved_sha256 to the output from digest; enable GTMBE_DZEN_AUTOPUBLISH=true for the configured process. Then:

    GTMBE_DZEN_AUTOPUBLISH=true python publisher.py publish --article local/article.json

A canonical article must be reachable in a separate anonymous Chromium browser and match its expected title and body before the receipt is marked PUBLISHED_VERIFIED. The observed permalink is persisted as PUBLISH_SUBMITTED_UNVERIFIED before that check. If moderation delays publication, run `python publisher.py verify --article local/article.json` later; this only reads the known link and never clicks Publish. A failure before a permalink is observed preserves the ATTEMPT_STARTED marker; reconcile in Studio manually. Never clear uncertain state to make a retry succeed.

Workflow: content generator -> owner-approved JSON (with GTMBE content_id) -> draft -> publication -> verified JSON receipt. The receipt's live_url can be copied into the existing master table. Do not schedule live runs until the real draft, cover, dialog, permalink and duplicate/recovery tests pass. Avoid GitHub-hosted runners for the authenticated profile; use an authorized persistent local runner with access-controlled storage.

## Remaining live work

- Confirm official RSS availability for this channel and prefer it if it provides reliable full-article import.
- Calibrate selectors against real DOM and check whether the editor preserves HTML pasted from Chromium. Adjust the adapter if the editor represents lists/headings/links in a different structure.
- Confirm the channel is identifiable in the editor and the canonical draft URL survives reopening, including autosave and cover handling.
- Verify the actual publication dialog, expected public permalink and public article. Test only an explicitly approved article.
- Add inline local image upload and exact visual cover verification if needed; initial implementation supports one local cover and text/link formatting. Add master-table receipt integration and scheduling after validation.

## Public-source observations (not verified against the GTMBE account)

- Independent public implementation: https://github.com/Andrrreyiv/dzen-publish — reported channel route `/profile/editor/id/{channel_id}`, separate editable title/body and a publish-confirmation dialog. These are hints for calibration only. This adapter does not reuse coordinate-based clicks, automated terms acceptance, CDP exposure, or the source's channel identity.
- Official author-channel announcement: https://t.me/s/zenforcreators/1909 — describes audience selection during publishing; verify the actual audience and exact selectors for GTMBE.

## Node.js calibration fallback

If Python Playwright is unavailable but Node.js Playwright is installed, the
same dedicated Chromium profile can be calibrated using:

    node inspect_browser.cjs local

Install the official `playwright` Node package in the project environment if
needed (`npm install --no-save playwright`, then `npx playwright install chromium`),
or set PLAYWRIGHT_PACKAGE to an already-installed compatible Playwright package
directory. This tool only opens Dzen Studio and reads structural inventories
on operator request. It does not automate login or publication. Keep the
profile and inventory private in local/. Python remains the publishing engine.

## GTMBE queue / master table bridge

The existing GTMBE pipeline can write owner-authored long-form article JSON
records (same content_id convention, exact article approval digest) into
local/inbox/. Do not feed it the short Threads owner_reviews queue verbatim.
The default command only plans work and exports platform receipts:

    python queue_bridge.py
    python queue_bridge.py --mode draft
    GTMBE_DZEN_AUTOPUBLISH=true python queue_bridge.py --mode publish
    python queue_bridge.py --mode verify

Each non-plan run processes at most one qualifying record. Add --content-id
to limit it to a particular article. Unknown attempt states and changed
digests are held for human reconciliation. The JSON receipt file
local/master-receipts.json uses content_id, platform, workflow_status,
live_url and provider_post_id; candidate_url is distinct from a verified
live_url. This is a local bridge, not an already-connected live master table
or cron job. Do not enable schedules until the authenticated E2E test passes.

## Mac always-on deployment (AmneziaVPN/system VPN)

The Mac can be the runner; no VPS is required. Keep the current network
settings intact. On macOS Amnezia's per-site split tunneling is IP/CIDR based:
https://docs.amnezia.org/documentation/instructions/vpn-split-tunneling/
Do not automatically alter VPN routes or guess CDN address ranges. Confirm
any direct-route exceptions against the actual connection first and separately
authorize that change. The health check reports whether the current OS route
reaches Dzen/VK via TLS, not whether it is direct or tunneled. A successful
check does not prove an authenticated editor session.

From this directory, prepare a private local inbox/config and a LaunchAgent
(every five minutes, no publication enabled by default):

    python3 prepare_mac.py
    python3 mac_runner.py

Inspect local/runner-status.json. The default runner.json is monitor-only.
To run at login, copy the generated plist into the standard macOS user
LaunchAgents folder and load it from an interactive Terminal:

    mkdir -p ~/Library/LaunchAgents
    cp local/launchagents/com.gtmbe.dzen.runner.plist ~/Library/LaunchAgents/
    plutil -lint ~/Library/LaunchAgents/com.gtmbe.dzen.runner.plist
    launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/com.gtmbe.dzen.runner.plist
    launchctl print gui/$(id -u)/com.gtmbe.dzen.runner

If the job already exists, inspect it and reconcile before loading again.
To stop: launchctl bootout gui/$(id -u)/com.gtmbe.dzen.runner.
The job requires an awake Mac and a logged-in user. It does not change sleep
settings or turn the VPN on/off. The profile lives under private local/.
Use the intended Python virtual environment to run prepare_mac.py once
Playwright and its matching Chromium are installed; the generated plist
uses that Python interpreter.

After an actual authorized Dzen draft / preview / cover E2E test, set
draft_calibrated=true and mode=draft in local/runner.json to allow scheduled
draft creation. Only after the exact approved test article was published and
verified publicly, set live_e2e_verified=true, live_enabled=true, mode=live.
Headless mode requires separate real-browser testing (headless_verified=true).
Every article still needs exact digest approval before live submission.
The runner never retries uncertain publication attempts, and checks a known
submitted permalink without reposting. VK reachability is observational only;
this runner does not publish to VK.
