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

Log into the intended GTMBE channel manually, then press Enter in the terminal. This reads the structural DOM: buttons, file inputs, editable regions, IDs, test IDs and accessibility labels; it does not export session data. Repeat for the Studio home, article editor, cover screen, saved draft state, publishing dialog and a known public article as needed. The actual publishing dialog may have multiple stages — calibrate the selectors without confirming publication.

Fill local/config.json with observed, unique CSS selectors and record the verification date. The channel selector must identify the intended author/channel in both Studio and editor. The draft_saved selector must identify a positive, durable save state. The published_link selector must be a link to the canonical article. The public body selector must identify only the article content (no dynamic recommendations or footer). Do not assume the example is a map of the live UI.

## Test then automate

    python -m unittest discover -s tests -v
    python publisher.py digest --article local/article.json
    python publisher.py draft --article local/article.json

The test suite includes a synthetic Chromium editor fixture with all network calls intercepted; success there does not prove compatibility with the live editor.

Draft mode is a real draft creation, not a public post. It checks channel identity, text parity, structural formatting, presence of a requested cover preview, and a positive save state. It stores the draft URL in local/ledger.json. It does not click Publish. A single persistent profile and persistent ledger are mandatory for scheduled runs.

After inspecting the completed draft and approving the exact title, HTML and cover digest, set approval_state=approved and approved_sha256 to the output from digest; enable GTMBE_DZEN_AUTOPUBLISH=true for the configured process. Then:

    GTMBE_DZEN_AUTOPUBLISH=true python publisher.py publish --article local/article.json

A canonical public article must be reachable and match its expected title and body before the receipt is marked PUBLISHED_VERIFIED. Any failure after an attempted write preserves an ATTEMPT_STARTED marker, requiring an operator to reconcile in Studio. Never clear uncertain state to make a retry succeed.

Workflow: content generator -> owner-approved JSON (with GTMBE content_id) -> draft -> publication -> verified JSON receipt. The receipt's live_url can be copied into the existing master table. Do not schedule live runs until the real draft, cover, dialog, permalink and duplicate/recovery tests pass. Avoid GitHub-hosted runners for the authenticated profile; use an authorized persistent local runner with access-controlled storage.

## Remaining live work

- Confirm official RSS availability for this channel and prefer it if it provides reliable full-article import.
- Calibrate selectors against real DOM and check whether the editor preserves HTML pasted from Chromium. Adjust the adapter if the editor represents lists/headings/links in a different structure.
- Confirm the channel is identifiable in the editor and the canonical draft URL survives reopening, including autosave and cover handling.
- Verify the actual publication dialog, expected public permalink and public article. Test only an explicitly approved article.
- Add inline local image upload and exact visual cover verification if needed; initial implementation supports one local cover and text/link formatting. Add master-table receipt integration and scheduling after validation.
