# Changelog — Vibration Analyzer

## Versioning (SemVer 2.0.0)

`MAJOR.MINOR.PATCH`, stored in `APP_VERSION` in `analyzer/config.py`. The window title shows the
product name only, without a version number.

| Segment | When it increments | Example |
|---|---|---|
| **MAJOR** (feature system / breaking) | A whole subsystem arrives, an existing calculation changes definition, the UI is redesigned, the log format breaks compatibility | A new "Spectrum" tab |
| **MINOR** (small feature) | One more switch, column, plot or export option | A "median of 3 points" checkbox |
| **PATCH** (fix) | Bug fixes, wording or layout only, no behaviour change | Fix heat-map colours, prevent label overlap |

Rules:

- A MAJOR bump resets the lower two segments (1.4.2 → 2.0.0); a MINOR bump resets the patch (1.4.2 → 1.5.0).
- Only finished releases get shipped; the binary is named after the version, e.g. `vibration-analyzer_v2.4.0`.
- A change that both adds something and fixes something takes the **higher** segment.

## Historical numbering

Early builds used `V56.6`, `V57.7` and so on, adding 0.1 per change; the numbers inflated and no longer
told you the size of a change. Semantic versioning starts here; anything before `V57.7` is pre-release
and is not renumbered:

| Old | New |
|---|---|
| V56.6 and earlier | development, unnumbered |
| V57.0 – V57.7 | 0.x development |
| **after V57.7** | **1.0.0** (first release) |

## Entries

### 2.8.2 — 2026-12-23 · Spectrum peak labels, hide absent strain channel, stat all-records only, tree context menu, grouped quick ops, remove Time tab

`APP_VERSION` 2.8.1 → **2.8.2**. No firmware change.

- **Spectrum peak labels no longer pile up.** `SpectrumPanel` now collects peak
  marks (frequency / amplitude) and places their `Hz` annotations after the
  final canvas draw, when the actual renderer and layout are in place.
  Candidates are tried nearest-first around each peak; labels avoid axes
  bounds, the legend, already-placed labels, other peak markers and the data
  curve itself, falling back to outer rings with a matching thin leader line.
  Layout is recomputed on canvas resize / sync.
- **Hide the strain channel when the data has none.** `has_strain` is now
  derived from file content for legacy `GridLog` (`STRAIN,` segment required)
  and scans the whole channel prefix for `PresbufLog`. When `_has_strain` is
  false the wave page no longer builds the bottom strain axis, the table hides
  the right strain table, the spectrum channel bar omits the strain checkbox,
  limit targets / export channels exclude it, and the statistics detail box
  omits its strain section. Mixed-format folders map `point` blocks' az data
  onto the IMU `az` column instead of mislabelling it as 应变片; point-only
  folders keep the existing single-channel 「IMU az」 display.
- **Statistics always counts every record.** Removed the 「记录范围：全部记录 /
  剔除应变片失败」 radiobuttons and `stat_scope_var`; `_stat_pick_rows` keeps
  all SNR-finite rows and reports invalid-strain counts as information only.
  CSV export / HTML report wording and the SG view notes were updated to
  「含应变片失效 n 条」 (still included in the denominator).
- **Directory tree right-click menu.** Right-clicking a file offers 「打开所在
  文件夹（选中该文件）」, 「打开文件夹」, 「打开文件」 and 「复制路径」; right
  clicking a folder opens it or copies its path. Uses Explorer `/select` on
  Windows (xdg-open / startfile fallback elsewhere).
- **Calculate page quick-op toolbar tidied.** Buttons now use uniform widths
  (10 chars, 12 for 6-char label) and are grouped into two rows (基础运算 /
  滤波 / 对消 / 组合 / 小波) with thin separators; 「对消诊断」 and 「自动频点
  陷波」 moved from the top button row into the matching lower groups.
- **Removed the Time tab.** Deleted `analyzer/extras/timeline.py` and the
  `page_time` tab / `_ensure_time` wiring; opening a time-log now shows a
  clear message. Tab count is now 10 (smoke updated); README/docs updated.
- `tests/smoke.py` passes all checks (10 tabs, spectrum / stats / calc / CSV
  flows unaffected).

### 2.8.1 — 2026-12-23 · Filter tab: accept `inf/nan` inside Calculate-page formula results (e.g. `baseline` head)

`APP_VERSION` 2.8.0 → **2.8.1**. No firmware change.

- **Fix: Filter tab rejected every block when the Calculate-page formula had
  NaN at the start.** The 「自动频点陷波」 formula
  `diff(square(baseline(notch(...), 32, 64)))` leaves its first 63 samples NaN
  because the 64-sample mean-baseline window is not full yet — normal for the
  Calculate page, whose statistics take maxima over finite values only. The
  Filter tab required the whole returned array to be finite and failed the
  block with 「计算页公式结果里有 63 个 inf/nan」; on
  `速度10_8g_4.0_10/pres_buf.log` (715 blocks) that made every block 一般 with
  no curve. `_calc_block_curve` now takes the criterion window (the last N
  points, default 64) first and requires at least 8 finite points there,
  filling remaining grid gaps inside the window by linear interpolation.
  If fewer than 8 finite values remain in the window a specific message is
  shown (「末尾 N 点里有 … 个 inf/nan，只有 k 个有限值」). Same log after the
  fix: 715/715 blocks evaluated, 良好 693 (96.9 %) / 一般 21 (2.9 %) /
  误触发 1 (0.1 %) / 不好 0.
- `tests/smoke.py`: 「筛选页·计算页公式同步」 additionally covers the
  leading-NaN `baseline` formula and the all-NaN error message.

### 2.8.0 — 2026-12-23 · Filter page rebuilt after `Cs1237ImuDataShow_V3.py`; defaults to the Calculate-page formula, report synced

`APP_VERSION` 2.7.0 → **2.8.0**. No firmware change.

- **The Filter tab is now a waveform-quality judge.** New pure-numpy
  `analyzer/dsp/judge.py` ports the reference script's evaluation:
  criterion curve = expression on the block's last N points (default 64);
  knee = maximum chord distance below the start→peak chord; angle = difference
  of the least-squares line slopes before/after the knee after normalising
  x to [0, 1] and y to [baseline, peak]; mono ratio = share of non-decreasing
  steps (2 % tolerance) from knee to peak. Threshold counts for three regions
  (`knee` / `all` / `tail`) classify each block as 良好 / 一般 / 误触发 / 不好
  (误触发 checked before 不好). The reference expression table
  (`halfmean / sma / diff / shift / step / where / clip / maxof / minof / pow /
  j_raw / j_norm / envelope`, `^` → `**`, `idx / n / pi / e`) is ported as-is;
  channel names accept both `accel_x…` and the project's `ax…`. Verified
  against the reference script: 0 mismatches on 407 curves.
- **Default criterion curve = the Calculate-page formula (用户口径).**
  `FilterPanel` now opens in 「计算页公式 (同步)」: it reads the formula
  currently active on the Calculate tab with the same line-selection logic as
  the Statistics tab (`_parse_calc_expr`), evaluates it per block with the
  Calculate page's own engine (`_eval_formula`, whole block → take the last N
  points) and honours 「自动频点陷波」 per-block / per-point formula tables plus
  the 起始点 / 截断点 range. Editing the formula on the Calculate tab and coming
  back rescans automatically. Reference-script presets, per-point fallback
  chains (with the 「回退时不救误触发」 switch) and custom expressions stay in
  the dropdown as secondary choices. On the 772-block sample log a scan takes
  about 0.2 s (`square(diff(az))`) to 0.6 s (`notch(az, …)`).
- **Filter tab UI** rebuilt around three rows of controls (criterion curve /
  expression / tail points / good angle / bad angle / mono ratio / threshold 1
  + count + region / threshold 2 + count + region / tail-window N / fallback
  lock / select-to-jump / rescan), a left plot area (selected block's criterion
  curve with knee, peak, fitted segments and angle callout; angle histogram;
  per-block angle scatter coloured by class) and a right panel (class-coloured
  per-block table, class summary with source line, quick bad-wave list with
  ‹ ›, export CSV, jump to the Wave tab). Layout adapts to narrow windows
  (`stack` under 980 px wide). Changing judgement parameters re-classifies the
  cached curves without re-reading data; changing the tail point count
  rescans.
- **Report export on the Filter tab is synced.** `_export_report` now has a
  dedicated `filter` section: formula source and formula text, KPI counts per
  class, class statistics table, threshold parameters, 误触发 / 不好 list,
  per-block result table and the chart image. `FilterPanel.report_data()`
  re-syncs with the Calculate page first, so the report always carries the
  formula currently in use. The report footer now credits 作者：周晓伟.
- **`_attach_log` ordering fix**: the Filter tab is refreshed after
  `refresh()` (and after `_avail_imu` is updated), so the Calculate panel has
  already reset its default expression for the new file's channels; opening a
  y-only CSV no longer leaves the Filter tab reading a stale `ax + ay - az`.
- `tests/smoke.py`: new case 「筛选页·计算页公式同步」 covering judge metrics /
  class precedence / fallback lock, the expression engine, whole-block
  Calculate-formula curves against `load_block`, per-block formulas, UI sync
  after a formula change, tail rescan, preset switching and the exported HTML
  report (formula / statistics / author).

### 2.7.0 — 2026-12-23 · Per-frame single-axis acceleration CSV (`y_raw`) support, sampling rate from `time_ms`

`APP_VERSION` 2.6.14 → **2.7.0**. No firmware change.

- **New log format `yraw_csv`** for the bed-mesh export
  `frame,capture_id,sample,time_ms,y_raw` (e.g. `BED_MESH_CALIBRATE_y_raw.csv`,
  86 frames / 257,158 rows in the sample file). The header alone selects
  `YRawCsvLog` (`analyzer/data/models.py`); `load_log` / `is_grid_log` /
  folder scanning accept it, and `FolderLog` reloads frames through the same
  cached CSV log path as `imu_csv`.
- **Only acceleration.** `y_raw` is the IC's raw Y-axis acceleration (verified
  point-for-point against the sibling `presbuf.log`: the last 64 values of
  frame 1 equal the log's `accel_y`). It is exposed as the single IMU channel
  `ay`; the other five axes are NaN, `has_strain = False`. Each frame is one
  point and one block (`sample = 1`), `x = frame, y = 0`, label `帧 N`,
  since the CSV carries no X/Y coordinates.
- **Sampling rate computed from `time_ms`.** The column is milliseconds
  relative to the trigger (negative, e.g. `-1522.15 … -0.15 ms`), converted
  to seconds and passed through `_estimate_fs` (mode of inter-sample
  interval). All 86 frames measure `dt = 0.5 ms` → **2000 Hz**; the log keeps
  per-frame `fs` in each block and the file-wide median in `log.fs`.
- UI: the file info bar shows frame count, point count, `y_raw → ay` and
  `采样率 2000.0 Hz（按 time_ms 估算）`; the waveform title / position line
  name the frame and per-frame fs; the Calculate tab's default expression
  falls back to `ay`, and the Filter tab auto-picks the first available
  channel instead of assuming `az`. Mesh / Timeline / Offset pages show the
  same "no timestamps / no mesh / no header metrics" notices as `imu_csv`.
- `tests/smoke.py`: new generator `make_yraw_csv`, header/format/channel/fs
  assertions (dt 0.5 ms → 2000 Hz), folder indexing, and a GUI pass over the
  Calculate + Statistics tabs on a synthetic 3-frame × 400-point CSV.

### 2.6.14 — 2026-12-23 · Per-block notch table no longer silently degrades to one shared formula

`APP_VERSION` 2.6.13 → **2.6.14**. No firmware change.

- **Root cause of the "97% / 94% / 96%" cells in the success-rate heat map.**
  The numbers in the user's screenshot match, cell for cell, the run where
  **all 772 blocks share block 0's three frequencies** (760/772) instead of
  each block using its own recorded `notch_freq_hz` (770/772). It was not a
  baseline-mean problem: with per-block frequencies the firmware 64/32
  baseline gives 770/772, and swapping in the trailing-32 mean only moves it
  to 752/772 — a different failure pattern entirely.
- `get_auto_notch()` identified the log by `id(log)`, so re-opening the same
  file (new object) was treated as "different file": the block→formula table
  was dropped while the expression box still held an auto formula, and the
  statistics page quietly fell back to one shared formula. The state is now
  keyed by `(path, n_blocks)` and `_auto_notch_revive()` rebuilds the table
  from the file's `notch_freq_hz` whenever the expression box still contains,
  character for character, one of the generated auto formulas. Hand-edited
  expressions are never dragged back to per-block mode.
- `_stat_params()` asks the calculate panel once more when no table is
  present, so the statistics page recovers per-block mode on its own.
- The statistics formula bar (and the CSV header) now say so explicitly when
  the file records per-block frequencies but a single formula is in use:
  "⚠ 所有块共用这一条公式 —— 文件里每块都记了 3 个频点，点计算页「自动频点陷波」恢复按块口径".
- Verified on `速度12_8g_4.5_15_4000/pres_buf.log`: 770/772 both on the normal
  path and after the state is invalidated; manual edit still falls back to a
  single formula and shows the warning.
- Smoke test `自动频点陷波（文件频点）` covers revive-after-state-loss and the
  warning.

### 2.6.13 — 2026-12-23 · Auto Notch now reproduces PRTouch's actual trigger chain; legend shrinks with window

`APP_VERSION` 2.6.12 → **2.6.13**. No firmware change.

- **The auto-notch formula now evaluates PRTouch's real algorithm, not just
  the right stage order.** Two software functions were still approximations
  of `prtouch_v3_wrapper.py` / `src/prtouch_v3.c`:
  - `notch(..., 1)` (4th arg `causal=1`) now implements the firmware's causal
    RBJ biquad: `Q = f0/8`, single-pass direct form with zero initial state,
    un-clamped float recursion state, output clamped to int16 and rounded —
    matching `_notch_filter` / `notch_apply`. Previously causal=1 required
    scipy `lfilter` with steady-state init and no-clamp; without scipy it fell
    back to zero-phase FFT band-stop (±14 Hz wide), which flattened the impact
    peak.
  - `baseline(x, 32, 64)` (new optional 3rd arg `span`) implements the
    firmware's `pres_tri_check` 64-point sliding window whose baseline is the
    mean of the **older** 32 samples `x[i-63..i-32]`, current sample minus it.
    Default `baseline(x, 32)` stays the trailing-32 mean for compatibility.
  - `_auto_notch_expr` writes
    `diff(square(baseline(notch(notch(notch(az, f1, Q1, 1), f2, Q2, 1), f3, Q3, 1), 32, 64)))`.
    `filter_chain` / `_apply_ops` parse the baseline span as the op parameter.
  - Verification on `速度12_8g_4.5_15_4000/pres_buf.log`: pass rate rises
    from 743/772 (96.2%, 29 blocks < 4.5) to **770/772 (99.7%)**; only two
    blocks (point (145,75), runs 23/24) read 4.18/4.25, their logged peak is
    0.94× the recorded `notch_threshold`, i.e. genuinely just-below-threshold
    records rather than formula error. `速度14_8g_4.5_15`: 667/668.
- **Calculate-tab legend font now shrinks with the window.** `_fit_legend`
  recomputes the legend fontsize from canvas width/height and the longest
  label on every resize (`_on_canvas_resize` now passes width too), clamped
  to ≥4.5 pt, so long auto-notch formulas no longer overflow the plot when
  the window is narrowed.
- Smoke test `自动频点陷波扫描` expects the 4-arg notch and 3-arg baseline form.

### 2.6.12 — 2026-12-23 · Auto Notch formula restored to firmware order: notch → baseline → square → diff

`APP_VERSION` 2.6.11 → **2.6.12**. No firmware change.

- **Correction of 2.6.11: the formula order was backwards.** The MF079 firmware
  (`M079算法固件/陷波去基线平方差分/prtouch_v3_wrapper.py`, `_notch_diff_noise`;
  `pres_notch_enable完整计算逻辑.html` §5.2/§8/§9) does three-stage notch →
  baseline → **square** → **diff**: `sq = (x - baseline)²`,
  `adiff = |sq[n] - sq[n-1]|`, and `notch_threshold = k × notch_noise` is in
  that squared-energy domain. `_auto_notch_expr` now writes
  `diff(square(baseline(notch(notch(notch(az, f1, Q1), f2, Q2), f3, Q3), win)))`
  again, so the statistics SNR peak and the file-recorded `notch_noise` are
  on the same scale. 2.6.11's `square(diff(...))` was a different quantity
  and its "494/494 pass" claim was wrong.
- 2.6.11's other change stays: statistics SNR threshold auto-follows the
  file's `notch_k` (4.5 in these logs).
- Smoke test `自动频点陷波扫描` expects `diff(square(baseline(...)))`;
  Calculate-tab tooltip and formula docstring updated to cite the firmware
  source and `_notch_diff_noise` / `pres_tri_check`.

### 2.6.11 — 2026-12-23 · Auto Notch formula matches firmware trigger (diff then square); SNR threshold follows `notch_k`

`APP_VERSION` 2.6.10 → **2.6.11**. No firmware change.

- **The auto-generated formula now squares after diff, not before.**
  `_auto_notch_expr` writes
  `square(diff(baseline(notch(notch(notch(az, f1, Q1), f2, Q2), f3, Q3), win)))`
  instead of `diff(square(baseline(...)))`. The old order computed the change
  of squared amplitude, which underestimates weak hits: on
  `速度12_8g_4.5_15_4000/pres_buf.log` only 491 of 494 strain-valid blocks
  reached 4.5× `notch_noise` (the on-screen ✘ row 4.3 was one of them), while
  diff-then-square makes **494/494 valid blocks pass** (min SNR 7.82; also
  494/494 on `速度14_8g_4.5_15`). This matches the firmware's squared-energy
  trigger threshold.
- **Statistics SNR threshold auto-follows the file's `notch_k`.**
  `ProbeLog` / `PresbufLog` also parse `notch_k` and `notch_threshold` into
  `block_meta` (`FolderLog` copies them through). When the opened file records
  `notch_k`, the statistics tab sets its SNR threshold (and slider/entry) to
  that value (4.5 in these logs) once per file, so `SNR = 撞击峰 / notch_noise
  >= notch_k` reproduces the firmware threshold instead of the generic 5. The
  user can still override the threshold manually afterwards.
- Calculate-tab tooltip and smoke test updated for the new formula order; GUI
  smoke test asserts the threshold auto-syncs to 4.5.

### 2.6.10 — 2026-12-23 · Statistics noise uses the file's recorded `notch_noise`

`APP_VERSION` 2.6.9 → **2.6.10**. No firmware change.

- **Statistics「噪声」 now comes from the log, not from the first 95% of `y`.**
  Every probe/presbuf block already records `notch_noise: <value>` (the noise
  floor measured by the firmware). `ProbeLog` / `PresbufLog` parse it into
  `block_meta(i)["notch_noise"]` (`FolderLog` copies it through), and
  `_stat_worker` passes it to `formula_metrics(noise_fixed=...)`.
  Noise = that recorded value; signal (撞击峰) is still `max(|y| over the last
  tail%)` of the Calculate-tab formula result; `SNR = 信号 / 噪声`.
  Logs without a `notch_noise` field fall back to the old `max(|y| over the
  first (100-tail)%)`.
- Formula footer, CSV and HTML report notes, and the Calculate-tab tooltips now
  describe the file-recorded noise; smoke tests write `notch_noise` into
  `make_probe_log` and assert the statistics rows use the file value
  (plus a direct `noise_fixed` check in `统计口径｜公式前95后5`).

### 2.6.9 — 2026-12-23 · Auto Notch reads the file's recorded `notch_freq_hz`

`APP_VERSION` 2.6.8 → **2.6.9**. No firmware change.

- **「自动频点陷波」 no longer scans the spectrum when the log records the
  frequencies.** Every `=== probe at …` block in the log carries
  `notch_freq_hz: f1, f2, f3` (the three notch frequencies measured by the
  firmware). `ProbeLog` / `PresbufLog` now parse it into
  `block_meta(i)["notch_freq_hz"]` (and `FolderLog` copies it through), and the
  Calculate-tab button builds each block's formula directly from those three
  frequencies with the existing fixed 8 Hz bandwidth (`Q = f / 8`) and baseline
  window. The in-file facts are per block / per run, so each block uses its own
  recorded triple; the expression box follows the current block when browsing.
  Only when a log has no `notch_freq_hz` field does the button fall back to
  averaging amplitude spectra per point (previous behaviour).
- **Statistics uses the per-block formula map.** `_calc_prm["by_block"]` maps
  block index → formula (fingerprinted as a whole); the statistics worker,
  footer, CSV and HTML report handle it (`by_point` remains for the fallback
  scan path). Status line reports "自动频点陷波（文件记录）：N 个测点 / M 块，
  共 K 组频点" plus the current block's three frequencies and run.
- Smoke test `make_probe_log` now writes `notch_freq_hz` lines; the GUI test
  `自动频点陷波（文件频点）` verifies the generated formulas use 40/80/120 etc.
  from the file, per-block expression sync, per-block statistics and exit on
  manual edit. The synthetic scan-fallback test stays as before.

### 2.6.8 — 2026-12-23 · Auto Notch: fixed 8 Hz notch bandwidth

`APP_VERSION` 2.6.7 → **2.6.8**. No firmware change.

- **「自动频点陷波」 uses a fixed 8 Hz total notch bandwidth (±4 Hz).**
  `_auto_notch_expr` now derives a per-peak Q = f / 8 instead of reusing one Q for
  every notch, so 87.18 Hz → Q ≈ 10.90, 61.54 Hz → Q ≈ 7.69, 174.36 Hz → Q ≈ 21.79.
  The baseline window is still inherited from the current expression (default 32).
  Status line / tooltip show "固定带宽 8 Hz / ±4 Hz".
- Smoke test `自动频点陷波扫描` checks every generated notch satisfies Q = f / 8.

### 2.6.7 — 2026-12-23 · 「自动频点陷波」: per-coordinate notch frequencies for statistics

`APP_VERSION` 2.6.6 → **2.6.7**. No firmware change.

- **New Calculate-tab toolbar button「自动频点陷波」.** Scans the opened log per
  coordinate (point): every block's single-sided amplitude spectrum (mean removed, Hann
  window, same as the peak list / Spectrum tab) is averaged within that point, the 3
  strongest peaks are taken (`_find_peaks` rules, ≥ 3 bins apart) and each point gets
  its own formula
  `diff(square(baseline(notch(notch(notch(az, f1, Q), f2, Q), f3, Q), win)))`.
  Q and the baseline window are inherited from the current expression (defaults 5 / 32);
  the scan channel is the axis referenced by the current expression (fallback: the Peak
  side-bar channel).
- **Per-point formula map drives Statistics.** `_calc_prm["by_point"]` carries
  `{point: formula}`; `_stat_worker` evaluates each block with the formula of its own
  point (fallback to the single expression), so the point-grouped SNR / pass-rate uses
  each coordinate's own notch frequencies. The statistics fingerprint keys on this map,
  so merely switching to another point (the expression box follows that point's formula)
  does not recompute.
- **Expression box shows the current point's formula.** Browsing to a block of another
  point swaps the text to that point's formula; editing the box by hand (or undo / reset /
  opening another file) leaves the adaptive mode and returns to the single-formula
  definition. Statistics footer, CSV and HTML report state that the per-point adaptive
  mode is in effect (CSV lists every point's formula).
- New DSP helpers `_auto_notch_freqs` / `_auto_notch_expr` (`analyzer/dsp/spectrum.py`)
  and `_scan_auto_notch` (`analyzer/extras/calc.py`), each point averages at most 48
  uniformly sampled blocks.
- Smoke tests: `自动频点陷波扫描` (synthetic two-point log → 3 peaks each, formulas differ,
  filter_chain parses the 3-notch + baseline chain) and `自动频点陷波（按测点）`
  (button generates per-point formulas, statistics numbers match manual
  `formula_metrics` with the point's own formula, switching points keeps adaptive mode,
  manual edit clears it).

### 2.6.6 — 2026-12-21 · SNR follows the Calculate-tab formula (no diff/square envelope)

`APP_VERSION` 2.6.5 → **2.6.6**. No firmware change.

- **Statistics SNR no longer uses `env = movmean(square(diff(xf)), 2)`.** Every block is
  now evaluated directly with the Calculate tab's formula: `y` = formula applied to the
  block, `noise = max(|y| over the first (100-tail)%)`, `signal (peak) = max(|y| over the
  last tail%)`, `SNR = peak / noise`. No implicit differencing, squaring or moving average
  is added by the statistics page any more; whatever the formula writes is the only thing
  that shapes `y` (if the formula itself writes `movmean(square(diff(...)))` that still
  works and is respected literally).
- **Any Calculate-tab expression with a channel variable is accepted.** `_parse_calc_expr`
  still prefers the old filter-chain lines (`notch` / `cancel` / `baseline` / `denoise`),
  then falls back to the first line referencing `ax..gz` / `raw` — so `abs(diff(az))`,
  `movmean(az, 8)`, `baseline(notch(az, 125, 20.83), 32)` etc. all feed the statistics.
  Single-axis formulas are applied to each statistics channel in turn (axis substitution);
  multi-axis formulas (`az - ay`) use the real per-channel data. When no formula is set,
  the fallback is a plain `notch(x, 250, 6)` (again without the envelope).
- **New `formula_metrics()`** in `analyzer/dsp/metrics.py` implements the split (fields match
  `block_metrics`; `env` is now `|y|`, time axis is length-matched for shortened formulas).
  `energy_envelope()` / `block_metrics()` are kept for compatibility.
- Tooltips, chart labels, CSV headers and the HTML report now say 「幅值 / 噪声 = max(|y| 前
  95%) / 撞击峰 = max(|y| 后 5%)」 instead of 「能量包络 / ADC²」; report and CSV record the
  exact formula used.
- Smoke tests: `formula_metrics` on identity / `abs(diff(az))` / `baseline(az, 32)` /
  fallback-notch cases, and the Statistics tab recomputing from a changed Calculate formula
  (`notch(az, 125, 20)`) with numbers matching a manual run.

### 2.6.5 — 2026-12-21 · highlight the frequency bands of a selected time span

`APP_VERSION` 2.6.4 → **2.6.5**. No firmware change.

- **The Spectrum tab no longer slices the signal to the selected span.** The spectrum is
  always computed from the full data (whole block, or whole point), so `N` and `df` stay
  unchanged when a time span is dragged on the Waveform tab. The checkbox is now
  「标出选中段频段」instead of「只分析选中时段」.
- **Selected-span bands are marked on the full-block spectrum.** The points inside the
  selection are windowed, zero-padded to the block length (same frequency grid) and
  analysed separately; frequency bands above 10 % of the segment's strongest peak are
  drawn as translucent coloured spans over the spectrum and listed in the info panel with
  their peak amplitude and energy share. Window-weighted detrend keeps a short non-integer
  cycle segment from creating a fake low-frequency band near 0 Hz. STFT draws the bands as
  horizontal outlines; all spectrum methods keep the full-block calculation.
- The Calc tab still has its own 「只算波形页选中的时段」switch and is unchanged.
- Smoke tests: `_segment_bands` numerically on a 650-point/120-point selection, plus the
  Spectrum tab keeping `N`/`df` fixed with a 50-point selection and drawing the band spans.

### 2.6.4 — 2026-12-21 · baseline then notch on the Calculate tab

`APP_VERSION` 2.6.3 → **2.6.4**. No firmware change.

- **`notch(baseline(az, 32), 125, Q)` now works instead of returning all NaN.** The mean
  baseline left its first `win-1` points empty (NaN), and the whole-signal notch filter
  (FFT or `filtfilt`) spread a single NaN across the entire result. All five filter
  functions (`lowpass` / `highpass` / `bandpass` / `bandstop` / `notch`) now fill NaN
  gaps with nearby values before filtering and restore NaN only at the original gap
  positions, so the result stays finite after the leading baseline hole and the point
  numbering is unchanged.
- **「应用滤波」now stacks onto the existing single-channel expression.** If the box
  already holds an expression that references only that channel (for example
  `baseline(az, 32)`), applying a notch wraps it inside:
  `notch(baseline(az, 32), 125, 20.8333)` — baseline runs first, then the notch — instead
  of adding a second line that filters the raw `az`. Further filters wrap the same
  nested expression; 「清除滤波」 restores the `baseline(az, 32)` line. The statistics
  tab parses the nested chain in that order (`base` → `notch`).

### 2.6.3 — 2026-12-17 · click pass heatmap cells to filter offset plots

`APP_VERSION` 2.6.2 → **2.6.3**. No firmware change.

- **Clicking a cell in the 探点达标图 (point pass heatmap) now switches the 坐标 (coordinate) filter.**
  The scatter plot, distribution histogram and detail table above refresh to that point, while the
  heatmap itself keeps showing all points (so you can click straight to another cell). The selected
  cell gets a white + amber outline, and hovering a coloured cell shows a hand cursor.
- **「3点取中位」 still applies.** The heatmap judges points from all data with the same rule as the
  tables, whether the median mode is on or off.
- **「每点最多块」 defaults to 0 (全部算完).** Previously it started at 20 and sampled blocks per
  point; you no longer need to clear the field every launch. Enter a positive number to cap or
  sample again.

### 2.6.2 — 2026-12-17 · stat table double-click jumps

`APP_VERSION` 2.6.1 → **2.6.2**. No firmware change.

- **Double-clicking a row in the statistics table now opens that record on the 波形 (Waveform) tab.**
  Before, the click only changed the current block while the window stayed on the statistics tab, so
  nothing appeared to happen. The per-point distribution table ("测点 … 按 SNR 降序") now jumps to the
  block by its global block index — the old "point → sample number" round trip could land on the same
  sample number of a different point. The 当前测点 table jumps to that sample and the summary table
  to that point's first block, all ending on the Waveform tab.
- **The 计算 (Calculate) tab follows the same click.** Its 自动刷新 box used to be the only path to a
  repaint; with the box unchecked it stayed on the previous block. A double-click now repaints it on
  the clicked block regardless of the box.

### Unreleased — presbuf 无坐标日志

- **New log format `presbuf`.** Blocks are separated by `##################` lines and carry `ref_time` / `imu_sensor` / `imu_time` / `accel_x..z` (no `=== probe at X=, Y= ===` header, no coordinates). `analyzer/data` now detects and indexes it as `PresbufLog` (subclass of `ProbeLog`, `fmt="presbuf"`): all blocks belong to point 1 and are numbered 1..N in file order, so every block is shown by the existing sample spinner / mouse wheel. Folder mode keys each file as its own point; missing axes (gx/gy/gz) are hidden in the UI, and `cs1237` strain blocks are parsed when present. The time page skips this format (no `ref_tick` / `t_z`).

### 2.6.0 — 2026-12-16 · live spectrum + host heartbeat

`APP_VERSION` 2.5.1 → **2.6.0**. `FW_VERSION` stays **2.4.0** (hardware revision unchanged), but the
firmware gained a `ping` command and two crash fixes found while flashing it for the first time.

**Host (`analyzer/`)**

- **Live spectrum.** The live panel gained a 波形 / 频谱 switch: the same six subplots swap their axes
  (time → frequency, ±value → 0…amplitude) and the titles report the dominant frequency and amplitude
  per sensor. It reuses `dsp.spectrum._amplitude_spectrum` (Hann, mean removal), so it matches the
  offline 频谱 tab. The frequency span follows the measured sample rate by default (hysteresis keeps
  the cached background from being rebuilt on every frame) or can be pinned to 100 / 200 / 500 /
  1000 / 2000 Hz.
- **Host heartbeat.** While the host holds the serial port — live capture, or the device page
  connected — it sends `ping` once a second (`ImuHeartbeat` in `imu/sources.py`). The firmware shows
  `HOST LINKED` / `HOST --` on the OLED from that; ESP32-S3's USB Serial/JTAG exposes no DTR/RTS, so
  the firmware cannot detect an opened port by itself. Serial writes now share a lock so the
  heartbeat cannot interleave with a command.
- `tests/smoke.py` covers the spectrum view (a 50 Hz tone must peak at 50 Hz) and the heartbeat
  thread.

**Firmware (`firmware/esp32/`)**

- New silent `ping` command (no echo, so it cannot corrupt the binary stream) plus a `HOST=` line in
  `status` and a sixth OLED row.
- **Fix: boot-time crash loop.** The USB ring buffer was hard-coded to 256 KB, but the board has only
  ~265 KB of heap at boot, so `data_pipeline_init` returned `ESP_ERR_NO_MEM` and `ESP_ERROR_CHECK`
  aborted — the board rebooted forever and the console never came up (host writes just blocked). The
  buffer is now sized from the free heap (at most half, at least 64 KB) and halves on failure.
- **Fix: absent sensor counted as present.** `lsm6ds_init` only warns on a WHO_AM_I mismatch, so a
  missing second sensor was still handed to the pipeline. Sensors that do not answer (0x00 / 0xFF /
  read error) are now left out; the firmware runs with one sensor and names the SPI3 pins in the log.

Verified on hardware (COM5, flashed): `SENSORS=1`, IMU1 `WHO_AM_I=0x6C`, `FIFO_OVR=0`, 22.8 °C, and
`HOST=--` flipping to `HOST=LINKED` after a `ping`. The second sensor did not answer on SPI3
(`WHO_AM_I=0x00`) — wiring still to be checked.

### Unreleased — dual IMU + OLED status display

Firmware `FW_VERSION` 2.3.4 → **2.4.0**; the host parser and live panel follow. The host half of this
work ships with `APP_VERSION` **2.6.0** above.

**Firmware (`firmware/esp32/`)**

- **Two LSM6DSO sensors at once.** The second one sits on its own SPI bus (`SPI3_HOST`, GPIO
  39/40/41/42, CS 42) so the two reads never contend for a bus; the first stays on `SPI2_HOST`
  (GPIO 12/11/13/10). `lsm6ds.c` needed no structural change — one handle already carries its own
  state, and `spi_bus_initialize` already tolerates `ESP_ERR_INVALID_STATE`.
- `data_pipeline` went from a singleton to two contexts: separate FIFO batches, separate
  continuous timestamps, per-sensor statistics and self-recovery, and `RB_USB_SIZE` doubled to
  256 KB (two streams halve the buffer time). `apply_config` / `cfg set` still write one shared
  ODR and full-scale pair to both sensors.
- **Sensors are told apart by the packet, not by a new header field.** The 16-byte USB header was
  already full, so IMU1 keeps `A5 5A` and IMU2 uses `A6 6A`; the 32-byte Wi-Fi / Flash frame puts
  the sensor index in its previously unused `reserved` field. Old firmware and old recordings keep
  decoding as sensor 0.
- **New `oled` component**: SSD1306/SSD1315 over `I2C_NUM_0` (SDA 8 / SCL 9, `0x3C`, 400 kHz),
  1024-byte framebuffer, hand-rolled 5×7 ASCII font, `BOOT` / `IDLE` / `REC` plus `T1` / `T2`.
  A Chinese glyph table is left as a hook. The refresh task runs on Core 0 at priority **1**, below
  `usb_stream` (5) and `cmd_console` (3), and repaints only on state change.
- **Temperature is read in the acquisition task, not the display task.** The display task lives on
  Core 0 and must never touch SPI: a single sensor at 3332 Hz already had no headroom. The
  acquisition loop polls `OUT_TEMP_L/H` at 1 Hz into a `volatile float` that the display task only
  reads.
- `status` now prints per-sensor statistics, `WHO_AM_I` for both, and the temperature readings.

**Host (`analyzer/`)**

- `imu_parse_stream` splits the stream by magic and keeps an independent sequence counter and
  drop accounting per sensor; the frame tuple gained a sixth element (sensor index). `imu_parse_frame`
  now returns the `reserved` field as that index, so Wi-Fi UDP and Flash replays distinguish the two
  sensors too. Drop counting stays per sensor and the returned `drops` is still an `int`, so
  `tests/shake_test.py` is unaffected.
- The live panel keeps one ring buffer per sensor and draws IMU2 as a dashed line in the same
  colour; axis ranges use the union of both sensors so neither is clipped, titles show both sets of
  min/max, and the status bar reports `IMU1 n 帧 · IMU2 n 帧`. With one sensor attached nothing
  changes.
- **Captured CSV is now 15 columns** — `sensor` is appended last, so existing column indices stay
  valid. Both sensors share one file.

Verified: firmware builds clean with no warnings (app image 0xd1110 bytes, 58 % of the app
partition free); `tests/smoke.py` passes (11 tabs, 9 figures, 21 axes, 45 curves) including three new
dual-stream parser cases; a scripted end-to-end run through the live panel produced 1000 + 1000
frames with correct per-sensor raw values, continuous sequence numbers and 15-column CSV rows.
Not flashed and not run against hardware — no board was connected.

### 2.5.1 — 2026-12-15

Windows-native toolchain, capture auto-save and repository housekeeping.

- **Everything builds and runs natively on Windows again** (the 2.4.0 Linux/WSL experiment is over).
  `scripts/idf.ps1` activates ESP-IDF v5.4.5 in a clean child PowerShell and calls
  `idf.py -C firmware\esp32`, so no `cd` is needed and an active conda/.venv cannot strip the
  toolchain from `PATH`. Default port is COM5, overridable with `-Port COM7`; `.vscode/tasks.json`
  exposes the same three commands as tasks.
- **Capture auto-save.** Pressing "开始采集" opens `imu_datas/imu_<date>_<time>.csv`, writes every
  batch with a single `writerows` call under its own lock (separate from the plot lock) and closes
  the file when capture stops. 14 columns: `seq, ts_us`, six raw values and six scaled values
  (`g` / `°/s`). `imu_datas/` is git-ignored, so captured data never leaves the machine.
- `analyzer/pages/` is now `analyzer/extras/`; the standalone `tools/bst_zoft_viewer.py` is gone.
- Firmware docs and ignore rules were folded into the repository root: `firmware/README.md` merged
  into `README.md`, `firmware/esp32/.gitignore` and `firmware/esp32/.vscode/` removed.
  `firmware/esp32/.clangd` stays, it is ESP-IDF specific and has no root counterpart.
- The working copy now lives at `E:\MY_LAB\VIBRATION_ANALYZER`. `firmware/esp32/build/` caches
  **absolute** paths and does not travel with the repository, so the first build after a move fails
  with "configured for project … not …" and needs `idf.py fullclean`; the trap is documented in the
  README's known-issues list.

Verified: `tests/smoke.py` passes at the new path (11 tabs, 9 figures, 21 axes, 45 curves); the
firmware was rebuilt from scratch after `fullclean` (app image 0xcb8e0 bytes, 59 % of the app
partition free). Not flashed: no board was connected during the check.

### 2.4.1 — 2026-12-15

IMU data-stall fixes, a faster device page and sensor-health diagnostics.

- **No more stalls or "dropped frames" under violent motion.** Three independent causes were fixed:
  - the plot redraw held the UI lock while the reader thread was blocked on the serial port — the
    live panel now uses a NumPy ring buffer and repaints only the dirty region;
  - the Windows DCB had `fInX` enabled, so XON/XOFF bytes inside the binary stream throttled the
    port — flow control is off, the read buffer is larger, backlog is drained on open and read
    errors are reported instead of swallowed;
  - the firmware's FIFO read loop could spin forever on an invalid tag — it now has a read budget,
    bails out on bad tags, counts overflow / tag / watermark events and can recover the sensor.
- **Timestamps are continuous.** Each batch used to reconstruct `ts_us` from the host's `now`, so
  polling jitter looked like dropped frames; the pipeline now accumulates the sample period and
  wraps on overflow.
- **Diagnostics.** `WHO_AM_I` is printed at boot, recovery attempts are counted, FIFO statistics
  appear in `status`, and `tests/diag.py` walks three stages when no data arrives.
  `tests/shake_test.py` drives a shake stress test from the host side.
- **Device page opens in about 0.2 s** (was about 2 s): the local IPv4 lookup runs in the background
  instead of blocking the UI thread.
- The serial console keeps LF line endings (`sdkconfig.defaults`), so binary frames are no longer
  corrupted by CRLF translation.

### 2.4.0 — 2026-12-14

Repository consolidation and a move to Linux. One repository, English names and docs, nothing in the
application's behaviour changed.

- `analyzer/` and the ESP32 firmware now live in **one repository**. The firmware's commits were
  merged under `firmware/esp32/` with subtree semantics (`read-tree --prefix`) instead of being
  referenced by a submodule pointer, so both histories survive in a single clone.
- **Build target is Linux.** `scripts/build.py` produces `dist/vibration-analyzer_v<ver>`, and
  `scripts/deploy.py` installs it into `~/.local/bin` with a `.desktop` entry. The Windows branch
  (Desktop copy plus Recycle Bin) is kept in the same scripts.
- **All file names and paths are English**: `waveform.spec`-style Chinese names replaced by
  `vibration-analyzer.spec` / `vibration-analyzer.ico`, `使用说明.html` → `docs/manual.html`.
  The manual and this changelog are written in English; `README.md` stays in Chinese.
- **Linux networking path**: `imu_local_ipv4()` gained a POSIX implementation (`ip -4 -o addr`,
  virtual interfaces filtered) and, when running under WSL, asks the Windows host for its LAN
  address and ranks it first — the board cannot reach the NAT'd `172.x` of the WSL VM. New
  `scripts/wsl-portproxy.ps1` forwards UDP 5005 from the host into WSL.
- Firmware project default is now resolved relative to the package (`firmware/esp32`), so the device
  tab points at the right place on any machine and still falls back to `~/projects/...` when frozen.
- Serial and USB handling needed no change: `ImuRawSerial` already had a POSIX branch, and every
  Windows-only call (`usbipd`, DPI, `os.startfile`) was already guarded by `os.name`.

Verified: `tests/smoke.py` passes on Linux (11 tabs, 9 figures, 21 axes, 45 curves); the frozen
binary starts with no arguments, with a log file and with a folder. Firmware not reflashed.

### 2.3.9 — 2026-12-14

Package renamed away from a third-party project's naming. Rename only, no behaviour change, no reflash.

- `klippy/` → `analyzer/`. v2.3.7 borrowed Klipper's directory naming, but this project has nothing
  to do with Klipper; the package now takes the host half of the product name.
- Imports, the `波形分析器.spec` entry point and `tests/smoke.py` follow; startup is still
  `python analyzer/main.py [log|folder]` or `python -m analyzer.main`.
- Every "equivalent to Klipper's …" note removed from the README, the manual, `firmware/README.md`
  and module docstrings; only this project's own host/MCU split is described.

Verified: smoke test passes (11 tabs / 9 figures / 21 axes / 45 curves); three exe start modes fine.

### 2.3.8 — 2026-12-14

Entry point renamed. Rename only, no behaviour change, no reflash.

- `klippy/klippy.py` → `klippy/main.py`: package name and module name were identical
  (`klippy.klippy`, "package.package"). Now the directory says which half it is and the file says
  what it does.
- `analyzer/app.py` reduced from 372 to 41 lines: 250 lines of re-exports nobody consumed were
  deleted; only the three mixins, `AnalyzerWindow` and `open_viewer` remain.
- `analyzer/pages/__init__.py` and the README gained a tab → file table.
- Spec entry and `tests/smoke.py` imports updated.

### 2.3.7 — 2026-12-13

Directory and naming restructure, split into host and firmware halves. Pure relocation, no
behaviour change, no reflash.

- New `klippy/` package, `waveanalyzer/` renamed into it; entry point `klippy/klippy.py`.
- `grid_viewer.py` → `app.py`; `GridViewerWindow` → `AnalyzerWindow`.
- `deepseek_python_20260921_909b14.py` deleted; its startup logic merged into the entry point
  (two copies of the same launcher were one maintenance hazard), which also gained multi-file support.
- `firmware/README.md`: version, flashing, console commands, protocol, known traps.
- `scripts/build.py` / `scripts/deploy.py`: build and release; version read from `config.py`.
- `tests/smoke.py`: synthetic log → window → 11 tabs → algorithm spot checks, one command.
- Nine historical `.spec` files collapsed into one, with the version read automatically.
- Manual and changelog moved into `docs/`.

### 2.3.6 — 2026-12-13

Code structure refactor (pure relocation, no algorithm or UI change).

- `grid_viewer.py` went from 20,208 lines to **390**: entry only, everything else in `waveanalyzer/`.
  - `dsp/` 11 files: basic / filters / wavelet / spectrum / mains cancellation / strain / metrics / mesh / knee / probe / offset
  - `data/` 3 files: parsing primitives / log models / loading and batch
  - `imu/` 4 files: protocol / local network / data sources / device parameters
  - `pages/` 14 files: one per tab; waveform / table / statistics split as mixins
  - `ui/` 6 files: kit / format / labels / mpl (lazy matplotlib) / pointdrop / shell
- The `deepseek_python_*.py` launcher was untouched and old names remained importable.
- Verified: three log formats parse identically, 21 algorithm outputs match the previous build
  bit-for-bit, and all 11 tabs render identically (107 UI elements compared).
- Host only, no reflash.

### 2.3.5 — 2026-12-13

- Fixed the PowerShell console that flashed whenever the device tab was opened: v2.3.4's
  `imu_local_ipv4()` shelled out without hiding the window.
- Fixed the USB / Wi-Fi stutter that came with it: the call blocked the UI thread for 0.3–1 s. All
  subprocesses now pass `CREATE_NO_WINDOW`, and the local IP list is cached for 60 s ("use my IP"
  forces a refresh).
- The two `usbipd` subprocesses hide their windows too.
- Firmware version check now uses the minimum compatible version (2.3.3), so a host-only patch no
  longer nags about reflashing.
- Host only, no reflash.

### 2.3.4 — 2026-12-12

- Fixed "use my IP" picking a VMware / WSL virtual adapter and leaving Wi-Fi UDP at 0 frames;
  `imu_local_ipv4()` now filters by interface name and returns real physical NICs, wireless first.
- Fixed UTF-8 decoding errors when PowerShell printed Chinese interface aliases.
- Firmware version macro bumped to 2.3.4.

### 2.3.3 — 2026-12-12

- Firmware gained `FW_VERSION` and a build timestamp; boot, `cfg` and `ver` all echo `VER fw=… build=…`.
- The host shows firmware version and build time after connecting, and warns in red when it does not
  match the host version.
- Requires flashing the matching firmware once.

### 2.3.2 — 2026-12-12

- Device tab collapsed to a single "send to device (no reflash)" button: one press sends sample rate,
  ranges and every Wi-Fi parameter.
- The separate Wi-Fi send button and the "read from device" button are gone; connecting reads the
  values back automatically.
- UI only, no reflash.

### 2.3.1 — 2026-12-12

Fixed the Wi-Fi online-update stutter; control area reduced to one button (PATCH, matching firmware
needs one flash).

- **Root cause**: v2.3.0 sent six `wifi` commands in a row. The first put Wi-Fi into *connecting*;
  the rest called `esp_wifi_set_config()` and were rejected
  (`ESP_ERR_WIFI_STATE: state is connecting, cannot set config`). SSID / password were never stored,
  the board kept reconnecting, and UDP looked "laggy".
- **New atomic firmware command `wifi set ssid|pass|ip|port|batch|enable`**: all six values arrive
  together and are applied once. Credential changes call `esp_wifi_disconnect()` first and wait for
  `WIFI_EVENT_STA_DISCONNECTED` before `set_config`, avoiding the state conflict entirely. Changing
  only IP / port / frames never touches the Wi-Fi driver (the TX task picks it up via `s_cfg_gen`).
- **One button in the Wi-Fi area**: "read from device" removed; `_push_wifi` now issues the single
  atomic command and fills the form from the echo.
- Built clean with ESP-IDF v5.4.5 in WSL.

### 2.3.0 — 2026-12-12

Wi-Fi UDP parameters became configurable online, through the same mechanism as sample rate and range
(MINOR).

- **New firmware `wifi` command**: `wifi ssid/pass/ip/port/batch/enable` set individual fields, and
  the `wifi` / `cfg` reply gained
  `WIFI en=... ssid=... ip=... port=... batch=... conn=...`. All Wi-Fi settings are stored with
  ODR / ranges in NVS (`imu_cfg`), effective immediately and persistent across power cycles.
- **`wifi_udp.c` supports runtime reconfiguration**: changing IP / port / frames does not rebuild the
  task; changing SSID / password reconnects. The values in `sdkconfig` became boot defaults.
- **The first flash is still required** so the Wi-Fi code and the `wifi` command exist
  (`CONFIG_IMU_WIFI_ENABLE` had never been enabled). After that, SSID / password / IP / port /
  frames per packet are all editable online.
- **UI**: the Wi-Fi area gained "send to device (no reflash)" and "read from device", sharing the
  online-config serial connection; the form fills itself on connect. "Write sdkconfig" remains as the
  compile-time default entry.

### 2.2.2 — 2026-12-12

Fixed the capture crash introduced in 2.2.1 (PATCH).

- **"Serial capture aborted: name 'flags' is not defined"**. While reworking drop statistics in 2.2.1
  the loop variable in `_sink` was renamed to `_flags`, but one leftover line still added drops using
  the old `flags` name. The first incoming frame raised `NameError`, the capture thread was caught by
  `except` and stopped — so "start capture" immediately popped an error and no data arrived. The
  leftover line is gone; the correct drop counter (derived from header timestamp gaps) accumulates
  outside the loop and is unaffected.

### 2.2.1 — 2026-12-11

Two problems that made the UI look fine while the data was wrong (PATCH).

- **Drop statistics for batch packets fixed.** The batch protocol has no sequence field; the host
  numbers samples itself, so the old "count sequence jumps" logic was **always 0** for batch packets
  and real firmware drops were invisible. It now uses header timestamp continuity: the next packet's
  `t0` should equal the previous `t0 + count × period`, and any surplus interval is converted into a
  drop count. Three cases are excluded to avoid false positives: device reboot (timestamps restart at
  zero), an ODR change mid-stream, and gaps beyond the per-packet limit.
- **The serial capture thread no longer dies silently.** `ImuSerialSource.run()` had `try/finally` but
  no `except`, so a stolen port, a device reset or a read timeout ended the thread while the UI still
  said "capturing" with the frame rate stuck at 0 and no error. It now records the reason, shows it
  and stops.
- **Duplicate controls removed from the device tab.** Sample rate and the two ranges were deleted from
  "IMU / sampling (compile-time defaults)" — they belong to the online configuration, and editing
  `sdkconfig` there never took effect (the firmware reads NVS at boot). "Write sdkconfig" no longer
  writes those three keys either. The section keeps chip, SPI clock and INT1 GPIO and is now titled
  "Hardware (compile time: requires a manual flash in WSL)".

### 2.2.0 — 2026-12-11

Changing parameters no longer needs a reflash (MINOR: new online configuration capability).

**Firmware**

- **Runtime reconfiguration**: `lsm6ds_apply_config()` rewrites `CTRL1_XL` / `CTRL2_G` and resets the
  FIFO BDR without re-initialising SPI or rebooting. The FIFO is switched to BYPASS first so samples
  taken with the old range are discarded instead of being converted with the new scale factor.
- **The pipeline accepts ODR changes at runtime**: `period_us` / `poll_ticks` in `imu_acq_task` were
  `const` and are now re-read every iteration. New `data_pipeline_apply_config()` sets `s_reconfig` so
  the acquisition task pauses briefly before the registers are touched.
- **NVS persistence plus `cfg` commands**: `cfg` (read back), `cfg odr N`, `cfg accfs N`,
  `cfg gyrfs N`, `cfg set <odr> <accfs> <gyrfs>` and `cfg reset`. Values live in NVS, `sdkconfig`
  became the factory default. The reply format is fixed (`CFG odr=.. accfs=.. gyrfs=..`) so the host
  can pick it out of the binary stream.

**Host**

- **A55A batch packets supported**: the firmware's "Bulk transmission" mode turned the USB stream into
  16-byte header + N×12-byte samples, while the host only understood 32-byte `AA55` frames and decoded
  nothing. New `imu_parse_stream()` handles both; batch packets have no CRC, so plausible
  `count` / `period` values are used to reject false headers.
- **New "online configuration" area on the device tab**: pick port → connect → read the device's
  actual settings → send; effective immediately, stored in device NVS, no WSL and no flashing. If the
  board is held by WSL, connect detaches it automatically.
- **The live tab reconciles ranges with the firmware first**: `_sync_from_device()` sends `cfg` and
  uses the device's real ODR / range before capture, so an online range change is not applied with the
  old scale factor.
- **The serial port is released on stop**: the worker was not attached to the source, so it kept the
  port after stopping, which broke the device tab and `usbipd attach`. `_stop()` now tears it down.
- **Leaving the device tab disconnects**, so switching tabs cannot hold the port.
- **Build / flash buttons removed from the UI**: flashing holds the serial port and has to move it
  between WSL and Windows, which day-to-day tuning does not need. `sdkconfig` is still readable and
  writable; real flashing is a manual `idf.py flash` in WSL. The log box remains, now showing online
  read/write results.

Notes:

- This firmware **must be flashed once by hand** (the UI no longer flashes) for `cfg` to exist; after
  that, parameter changes need no flashing.
- Old firmware has no `cfg`, and the UI reports "no device configuration".

### 2.1.1 — 2026-12-11

Aligned the UI with the firmware's configuration (PATCH: synchronisation fixes only).

- **ODR dropdown missing the top steps**: the UI hard-coded `104–1666` while `encode_odr()` already
  supported `3332 / 6664`. With 6664 in `sdkconfig` the read-only combobox showed blank, as if nothing
  had been read. The candidate list is now `IMU_ODR_STEPS`, matching the driver one to one.
- **Unknown ODR values no longer show blank**: `_load_config()` appends an unlisted value to the list
  and selects it instead of losing it to `readonly`.
- **The device tab read a single snapshot**: the panel is created lazily and called `_load_config()`
  once, so later edits in WSL never appeared. It now re-reads quietly on every tab switch.
- **The live tab did not track ODR / range**: `_preset_from_project()` ran once in `__init__`. It now
  re-synchronises each time live mode is entered (while not capturing) and refreshes `_asc` / `_gsc`.
- **Clearer invalid-ODR message**: it lists the hardware steps and states that the top step is 6664,
  not 6667.

Non-code notes:

- The LSM6DSO tops out at 6.66 kHz, which the firmware represents as **6664**. Passing 6667 makes
  `encode_odr()` return `-1` and initialisation fails with `unsupported ODR 6667 Hz`.
- The project `sdkconfig` still used `CONFIG_IMU_ODR_HZ=416`; `IMU_INT1_GPIO` had been set to `-1`
  (no INT line on this board, so FIFO polling) — that was the earlier "only 20 Hz" root cause.

### 2.1.0 — 2026-12-11

Fixed a run of "start capture does nothing" and "flashing cannot open the port" issues, and let the
serial port move automatically between Windows and WSL (MINOR: new automatic behaviour).

- **The serial handle was not released on stop**: `ImuSerialSource` exited without `close()`, so the
  port stayed held and `usbipd attach` failed with `Could not open /dev/ttyACM0`. The thread now closes
  the handle, and `_stop()` waits for it to really finish (1.2 s at most).
- **Windows COM ports were opened without a DCB**: after `os.open("\\\\.\\COMx")` the baud rate stayed
  at 9600. `_setup_win_comm()` now writes the DCB, calls `SetupComm(64K)` and sets a read timeout of
  "whatever is available", otherwise `os.read` blocks until the buffer fills.
- **USB capture did not guarantee the stream was on**: with `CONFIG_IMU_USB_STREAM_DEFAULT_ON=n` the
  port opened and read fine but no frame ever arrived. The capture thread now sends `stream usb on`
  first (idempotent; the parser skips the echo).
- **`idf.py` false "is currently active in the environment"**: it compares the `PYTHON` value in
  CMakeCache with `sys.executable` as plain text (no symlink resolution). EIM's shim starts with
  `python` while the cache says `python3`, which triggers the error and a `fullclean` demand. The
  cache is aligned before building now.
- **New: automatic port hand-over when flashing.** "Build + flash" attaches the ESP32 from Windows to
  WSL first and detaches it afterwards, so the waveform tab can capture straight away. "Build" alone
  leaves the port alone.

### 2.0.0 — 2026-12-11

New (MAJOR: a whole live-acquisition subsystem plus a new "Device" tab):

- **Live waveforms inside the waveform tab**: a "live capture" toolbar button switches that tab to
  live mode in place (no extra window). Clicking again, or "exit live", returns to file playback. Each
  axis gets **its own panel** (2 columns × 3 rows) with the same colours, fonts, grey toolbar and
  bottom zoom bar as file playback.
- **Three sources**: Wi-Fi UDP, USB serial (ESP32-S3 native USB-CDC) and demo data for checking the UI
  without hardware. UDP port, serial port, baud rate and time window are editable in the tab.
- **Protocol copied 1:1 from the firmware**: 32-byte frame (`AA55` + seq + ts_us + gyro×3 + accel×3 +
  flags + CRC16-CCITT), with automatic framing, drop counting by sequence and separate CRC error
  counting.
- **Range conversion follows the configuration**: ±2/4/8/16 g and ±250/500/1000/2000 °/s each have
  their own LSB table, switching takes effect immediately.
- **Live readouts in every panel title**: `min / max / mean`, formatted like file playback.
- **Bottom rows**: instantaneous values (AX…GZ), frame rate versus the configured ODR, total frames,
  drops and CRC errors.
- **CSV export**: raw int16 and converted values written together, 14 columns.
- **New "Device" tab**: reads and writes the WSL project's
  `sdkconfig` (firmware project root, i.e. `firmware/esp32` today) — chip, ODR, accel /
  gyro range, SPI clock, INT1 pin, Wi-Fi SSID / password / target IP / port / frames per packet, USB
  auto-stream, mount point and flush threshold. A backup is taken and the file replaced atomically
  (`os.replace`).
- **Build and flash from the tab**: calls ESP-IDF in WSL (EIM's `activate_idf_v5.4.5.sh`) with
  "build", "flash" and "build + flash" buttons, logging into the tab's text box.

Fixed:

- **The capture thread crashed reading Tk variables**: `_sink` read an `IntVar` from the capture
  thread, which raises `RuntimeError: main thread is not in main loop` and killed the thread (0 frames
  forever). Ranges are now converted to plain floats on the main thread and the thread only reads
  floats.
- **The two bottom rows of the live tab were squeezed to zero height**: the panels were packed with
  `expand=True` first and consumed all vertical space. The bottom rows are packed first now and the
  panels only take what is left.

### 1.0.4 — 2026-12-02

Fixed (PATCH):

- **A whole row of measuring points disappeared (Y=40)**: `PointLog` built its index from
  `=== POINT #N X= Y= ===` group headers only and ignored the `X=` / `Y=` in record headers. Re-test
  blocks appended at the end of a file use `--- 2026-11-30_13-46-19 X=145.000 Y=40.000 ... ---` with
  no group header, so they inherited the last point's coordinates — the whole Y=40 row and part of
  Y=75 collapsed into (145,145), leaving 16 points on the offset tab and inflating that point's block
  count. Coordinates are now read per block header, falling back to the group header only when absent.
- **Coordinate drift when probing the same point repeatedly**: the same cell drifts 0.1–1 mm
  (`75.000 / 75.488 / 75.500 / 75.513 / 76.000`), which produced extra phantom "points" and thin
  striping in the heat map. Values are now merged into the main grid value with a 1 mm tolerance
  (points are 35 mm apart, so no false merges); the raw coordinates stay in `x_raw` / `y_raw`.
- **Per-point reading assumed contiguity**: `load_point_all` read "from the first block to the last
  byte"; after reordering, blocks of one point can be scattered through the file and other points got
  pulled in. It now reads block by block using `(offset, end)`.
- Result: two merged pres_wave files give 25 points (5×5), 16/25 pass with the 3-point median, no
  "insufficient samples", and the report matches.

### 1.0.3 — 2026-12-02

Fixed (PATCH):

- **The heat map painted non-existent cells grey ("insufficient samples")**: the grid is the full
  Cartesian product of X and Y, and empty cells defaulted to -1, so they looked like extra offset
  points. Empty cells are now transparent; only "has a probe point but too few samples" is grey. With
  the real logs (16 points, Y=75 having only X=145) the other four cells no longer appear.
- **Selecting two logs only analysed one (half the groups)**: starting via file association or the
  open dialog only took the first path. Startup now accepts multiple files and the dialog allows
  multi-selection; both merge (same-coordinate data concatenated).
- Reference: one file at 500 blocks/point → 167 groups; two merged at 1000 blocks/point → 334.

### 1.0.2 — 2026-11-29

- Redesigned the icon (oscilloscope trace plus a pass/fail heat grid), replacing the PyInstaller default.
- A desktop shortcut with the new icon was added and the window icon updated.
- **The program was renamed** to its product name across the title bar, binary name, shortcut, icon file
  and spec; the title bar deliberately omits the version (which stays 1.0.2).
- Convention: every new build replaces the previous one (the old file goes to the Recycle Bin, so it
  can be restored).
- Type: PATCH (appearance assets only).

### 1.0.1 — 2026-11-29

Fixed (PATCH, bug fixes only):

- **Merged files plus "median of 3" could mark a few points "insufficient samples"**: when several logs
  are merged, data of one coordinate is concatenated into one long series; some points appear in only
  one file with 2–3 raw probes, which the 3-point median collapsed into a single group that the old
  check rejected — grey cell, excluded from the pass rate. Such points now fall back to the raw probe
  values for range / standard deviation and are judged normally, with the cell annotated "raw N blocks"
  and the report "(raw)". Only points with a single genuine probe remain "insufficient".
- Verified: with two real logs (8050 blocks / 30 points) the insufficient count dropped from 14 to 0;
  three synthetic logs confirmed 4+5+3=12 concatenated probes, four consecutive groups under the
  3-point median, and correct multi-point evaluation.

### 1.0.0 — 2026-11-29

First semantic-versioned release, based on the old V57.7.

Fixed:

- **The probe pass/fail plot had its colours shifted**: pass was grey, fail green, no-data red. Now grey
  = insufficient samples, red = fail, green = pass, with a three-segment legend.
- Points with a single value (one raw block, or one group after the median) used to count as a pass;
  they are now **insufficient samples** and excluded from the pass rate.
- With "median of 3 points" enabled, cell counts said "N blocks"; they now follow the active rule
  ("N groups").
- In the all-points view, labels of many narrow points at the end overlapped into a blur; labels that
  would collide are now skipped based on plot spacing.

Other:

- Version numbers became semantic, the title bar shows `v1.0.0`, and the hard-coded `V56.6` is gone.
