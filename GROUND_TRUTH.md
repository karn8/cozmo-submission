# Measure a full sweep

Create a fresh worksheet directory using the counts you made in the room. The numbers in this command are examples.

```powershell
.\.venv\Scripts\python.exe ground_truth.py init data\evaluation --books 60 --items 8
```

Fill the three UTF-8 CSVs before reviewing the app's predictions. Keep one row per physical object, including duplicate copies and unreadable books. Add rows for any missed objects, keeping references unique. Choose your 20 spines and 15 book prices across both clear and difficult shelves before comparing results.

- **books.csv** — Use `shelf` for the shelving unit and `position` for the shelf level and order. Set `legible` to `yes` or `no`. Hand-read the specific work title for every legible spine. Enter both `height_cm` and `thickness_cm` on each sampled book. Leave those cells empty elsewhere.
- **Price columns in books.csv** — Enter the amount in `price`, `new` or `used` in `price_kind`, the sweep currency code in `currency`, and the local listing's `source_type`, `source_url` and `checked_on` date (YYYY-MM-DD). Use consistent labels such as `retailer` and `used listing`. Match editions and condition when checking prices. Use plain numbers with a decimal point.
- **items.csv** — Give every non-book a description and one category from `shelving`, `furniture`, `electronics`, `appliance`, `lighting`, `artwork`, `decor`, `other`.
- **room.csv** — For a rectangle enter tape-measured length, width and height in metres. Gross wall area includes openings and shelving. For any other shape enter `other`, calculate floor and gross wall areas in square metres, and record the tape measurements and calculation in `notes`.

After the sweep, match objects by frame and position. Enter each matching packet line's `id` in `packet_id` once, even when the title or category is wrong. Leave it blank for a missed object. For each price sample open the packet quote's URL and enter the observed `packet_source_type`. Keep a copy of the exact packet used for scoring.

```powershell
.\.venv\Scripts\python.exe ground_truth.py score data\evaluation data\sweeps\<id>\claim_packet.json
```

Use the path to `claim_packet.json` from the extracted **Download with photos** ZIP in place of `data\sweeps\<id>\claim_packet.json`. The command refreshes **results.csv** with all pass bars and **comparisons.csv** with the individual matches, misses and extra predictions. Keep these files alongside the three hand-filled sheets.

## Scoring choices

- Book count uses all packet book lines. The scene check requires 60 books, two shelving units and eight non-book items.
- Title percentages divide by every human-legible spine. Matching ignores case, spacing and punctuation. Any incorrect nonempty prediction counts as confidently wrong. A blank title misses the identification target.
- Height, thickness and price use separate mean absolute percentage errors. Individual errors appear in the comparisons. Too few samples yield `INCOMPLETE`. A missing estimate, different price source type or missing quote URL or retrieval date fails its sample group.
- Non-book recall divides correct category matches by the entire physical list. Floor and wall errors use the tape measurements. Packet time comes from `metrics.time_to_packet_s` and must be below 300 seconds.
