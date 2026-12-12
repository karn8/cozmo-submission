# Cozmo architecture

```mermaid
flowchart TD
    Browser[Camera and microphone] <--> Server[FastAPI WebSocket]
    Server <--> Guide[Gemini Live guide]
    Server --> Frames[Saved JPEGs and transcript]
    Frames --> Detector[Sharp frames to Gemini Flash-Lite]
    Detector --> Track[OpenCV tracking and shelf map]
    Track -->|Where to point next| Guide
    Track --> Inventory[SQLite inventory and review]
    Frames --> Scale[Calibrated measurement marks]
    Inventory --> Scale
    Inventory --> Prices[Retailer offers and exchange rates]
    Inventory --> Packet[Claim packet]
    Scale --> Packet
    Prices --> Packet
    Packet --> Export[JSON, HTML report and evidence ZIP]
```

**Capture.** The browser sends microphone audio and sampled JPEGs. Gemini Live guides the conversation and handles interruptions. A second model reads selected frames. The detector takes the sharpest steady frame from each pair and retains only one waiting frame. If the primary detector is rate-limited, processing switches to a second Flash-Lite model for the rest of the walkthrough.

**Inventory.** The detector returns boxes, visible text and capture issues. OpenCV aligns overlapping frames so close-ups update the corresponding shelf positions. Two physical copies can each have their own record. The shelf map tells the guide when to ask for a clearer view. SQLite preserves reviewed edits, links entries to saved frames and keeps unidentified items available for review.

**Measurements.** The reviewer marks a known length in a saved frame. That length divided by its pixel span gives the scale for objects in the same plane. Calibrated room spans give floor area and gross wall area. Marked shelving rectangles give shelf coverage. Dimensions without a valid scale stay blank.

**Valuation.** Python checks retailer listings for identity, condition, stock and currency. It uses dated Frankfurter exchange rates when an offer is converted. Books can have separate new and used amounts. Generic room items can have a sourced range. Special copies and unconfirmed artwork go to review. The optional second-market comparison uses the same books on both sides. Its amounts are excluded from the claim totals.

**Audit.** The report, JSON and archive come from the same inventory, frame references and saved quotes. The packet records interrupted processing, unsupported dimensions and missing prices for review. A short Gemini Live request reads a recap generated from that packet.
