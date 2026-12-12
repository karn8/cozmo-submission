# Cozmo · Library contents claim agent

Cozmo guides a camera walkthrough, tracks books and room contents across frames, and builds a claim packet with photos, sourced prices, measurements and a review queue.

[Assignment](ASSIGNMENT.md) · [Architecture](ARCHITECTURE.md) · [Ground truth and scoring](GROUND_TRUTH.md) · [Failure log](FAILURES.md)

## Run locally on Windows

From the project directory, use Python 3.12 and `uv`. Copy `.env.example` to `.env` and set `GOOGLE_API_KEY` to a Gemini key with access to the Live and Flash-Lite models.

```powershell
Copy-Item .env.example .env
uv venv --python 3.12
uv pip install -r requirements.txt
.\.venv\Scripts\python.exe -m uvicorn app:app --host 127.0.0.1 --port 8000
```

Open [Cozmo](http://127.0.0.1:8000/) on the server computer.

On macOS or Linux, use `cp .env.example .env` and `.venv/bin/python` in place of the Windows commands. Run the test suite with `python -m unittest discover -s tests -v` from the virtual environment. The tests use mocked model and retailer responses.

## Test with a phone camera

To open Cozmo directly on the phone, use a trusted HTTPS address the phone can reach. If both devices are on your Tailscale network, keep the server on loopback and run `tailscale serve http://127.0.0.1:8000` on the PC. Open the HTTPS address it prints on the phone, allow the camera and microphone, and use the rear camera. Keep access restricted to devices you trust. [Tailscale Serve](https://tailscale.com/docs/features/tailscale-serve)

If your phone offers USB **Webcam** mode, connect it to Windows with a data cable and select it as your browser camera. You can use the existing localhost page and the PC microphone. [Pixel USB webcam instructions](https://support.google.com/pixelcamera/answer/14274129)

### Cloudflare phone preview

The phone preview opens from a private invitation link. It needs the PC app and Tunnel connector running. The Worker signs requests to the PC, and the preview accepts only fresh signatures. New photos and claim packets on this link are stored in `data/phone-preview/sweeps/`.

The preview server can reload Python edits directly from the workspace. Once its verification key and the Worker are configured, start the preview with PowerShell.

```powershell
$env:WATCHFILES_FORCE_POLLING = 'true'
.\.venv\Scripts\python.exe -m uvicorn phone_preview:app --host 127.0.0.1 --port 8010 --reload
```

If the Tunnel connector restarts, update the Worker's `UPSTREAM` secret to the new tunnel address. The phone link can stay the same. The Worker source is in [deploy/phone-preview.mjs](deploy/phone-preview.mjs).

## Capture and review

1. Select **Country** and **Currency**. Retailer search runs on finish by default. Clear the checkbox to defer it.
2. Choose **Start walkthrough** and allow the camera and microphone. Start wherever is easiest and pan slowly. When you reach a shelf, show the whole shelf, then move closer when the guide asks. Keep a couple of spines in view as you pan and finish each shelf before moving on. Show other possessions, walls and floor too. Include a known-length edge in straight-on views you plan to measure. Keep people and personal documents outside the frame.
3. Follow the guide's requests to pause, move closer or adjust the angle. If a spine is still unreadable, Cozmo asks for another view during the walkthrough. Speak corrections as you go. Cozmo flags recognized corrections for review. **Notebook** shows camera guidance, **Evidence** shows saved frames and detections, and **Inventory** fills with provisional records.
4. Say “Okay, it’s done” or choose **Finish walkthrough**. Pending detection gets up to 12 seconds. **Packet** shows the inventory while pricing runs in the background. Select **Check prices** to see the quotation and **Hear summary** to replay the recap. Use **Review** to check each item against its photo. Remove duplicates, add missed items from saved evidence and leave unreadable titles blank.

## Measure saved frames

In **Packet → Measure saved frames**, select a frame and tap both ends of a **Known distance**. Enter centimetres and choose **Save measurement**. Repeat per frame. Apply the scale to outlined items only when they share the reference plane. Perspective affects accuracy.

Mark the full room length, width and ceiling height on calibrated views. For an L-shaped room also mark both dimensions of the missing corner. For each shelving unit mark opposite corners once using **Shelving rectangle**. The report shows gross wall area including openings and separate shelving coverage. Unsupported dimensions stay blank.

## Prices and export

**Check prices** opens the saved quotation or waits for the background search. The quotation lists room items first and books second. **Refresh prices** searches configured retailers in India, the US, the UK and Australia. If the first pass leaves gaps, Gemini can suggest alternate search terms for another retailer lookup. Cozmo checks the product page for identity, stock, condition and currency before saving an offer. BooksWagon and Books and You extend Indian book coverage. Remaining gaps can trigger a foreign-market lookup. Currency conversion uses dated Frankfurter rates. The packet records listing links, retrieval dates and conditions.

Special copies, high-value books and artwork go to appraisal. For a verified print enter only `confirmed print` in Notes and confirm the item. Use **Refresh prices** after edits. The comparison button looks up up to ten of the same books in the UK (or India for a UK claim) and adds a side-by-side table to the report.

Use **Download with photos** for a ZIP containing `claim_packet.json`, `report.html` and referenced JPEGs. Extract the ZIP before opening the report. **Export JSON** in Inventory gives just the inventory. Choose **View saved claim** to continue reviewing.

## Data and tools

Gemini Live (`gemini-3.8-live`) receives microphone audio and sampled frames during the walkthrough. Readback uses the same voice in a short request with draft counts and pricing coverage. Gemini Flash-Lite (`gemini-3.5-flash-lite`, with `gemini-3.1-flash-lite` on rate limits) receives selected JPEGs. Retailer queries send item names and relevant identifiers. Cozmo discards raw audio and saves frames, transcript, observations, measurements, prices and SQLite inventory under `data/sweeps/<id>/`. Keep `.env` and `data/` private.

FastAPI serves the browser and WebSocket. OpenCV matches overlapping views. Python calculates totals and Jinja renders the report. OpenAI Codex assisted development and Playwright checked browser workflows.

## Reference decisions

The [reference app](https://github.com/Shubhamsaboo/awesome-llm-apps/tree/0f3893b9edc05dab49374dd4b5b8a2649c74c35c/voice_ai_agents/insurance_claim_live_agent_team) supplied the WebSocket media pattern and interruption handling. Cozmo added an audio worklet, timestamped evidence, tracked inventory and an itemized packet. We dropped the mock policy lookup, claim graph, avatar and sketches. The reference browser tests used mocked media. The hardware check used Cozmo.
