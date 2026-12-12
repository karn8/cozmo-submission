# Failure log · December 12, 2026

The integration test fed a public shelf photograph through the browser camera with silent microphone input. It used live Gemini services and retailer requests. The image shows 11 copies across seven titles. Three model responses contained 33 observations. Tracking produced 11 records and kept the adjacent duplicates. A separate offline replay of a moving wardrobe sweep grouped 86 observations into 18 provisional records. The physical count still needs verification.

## 1. Guidance arrived late

The first shelf detection took 10.703 seconds, exceeding the ten-second hint expiry. The guide requested a hold at 20.594 seconds into the sweep. The fix compares a delayed frame with the latest 64 × 36 grayscale preview. On replay the first request passed the age check at 12.766 seconds, 7.828 seconds before the original request. Stale and changed previews failed the check. This measures eligibility. Speech onset after the change still needs a live timing check.

## 2. The last frame lost its analysis

The 12-second finish window expired while processing frame 0024. A static test image hid the impact on coverage. During a walk, a final shelf could disappear from the inventory. The packet now flags the interrupted frame and includes its JPEG in the archive. A reviewer can add missed items from that photo. The next experiment is to skip nearly identical queued frames and prioritize previously unseen shelves.

## 3. A price could come from a different market

Only five of 11 copies had an Indian replacement offer. Four more used US replacement listings, and all eight used-book prices came from US listings. The packet records the market, exchange rate and date and flags foreign offers. Two replacements and three used values stayed blank. A UK comparison returned eight replacements and seven used values for ten copies. A sourced asking price can still be the wrong edition or condition. The next check is a blind comparison against 15 hand-checked offers.

## Timing and cost

| Stage | Observed time |
| --- | ---: |
| Camera capture | 23.67 s |
| Successful detection and tracking requests, overlapping capture | 10.703, 7.890, 9.719 s |
| Final processing window | 12.00 s |
| Retailer lookup, 28 searches | 7.531 s |
| Measurement computation, no calibration marks | <0.001 s |
| Capture stop to first saved prices | 19.73 s |

Estimated model cost was USD 0.017723 for Live media and successful detector tokens. Live text, cancelled work and retries are outside this estimate. The packet records the rate source. The timing excludes manual review and the optional second market.

With two more weeks I would test moving sweeps across several rooms, measure duplicate and missed-shelf rates, add perspective correction using four reference corners, and validate local edition matching. The [full evaluation](GROUND_TRUTH.md) requires a physical count, tape measurements and independent price checks.
