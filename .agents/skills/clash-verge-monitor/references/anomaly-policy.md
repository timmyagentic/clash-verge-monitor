# Anomaly Policy

The runtime uses deterministic policy version 4. It does not ask a model to classify traffic.

## Windows And Coverage

- Default analysis window: 7 calendar days ending on the requested date.
- Requested baseline: the preceding 30 calendar days.
- Robust comparisons require at least 7 active baseline days. Fourteen active days raise confidence to `high`.
- Missing calendar days are not silently presented as observed traffic days.

## Cases

- `high_process_usage` / `high_host_usage`: informational absolute volume threshold of 500 MiB per active window day.
- `new_process` / `new_host`: at least 500 MiB in the window with zero traffic in the available baseline.
- `process_spike` / `host_spike`: current daily average is at least 3x baseline and exceeds a median/MAD robust limit.
- `sustained_*_spike`: the robust spike limit is exceeded on at least 3 window days.
- `*_upload_spike`: at least 200 MiB uploaded and the robust upload baseline is exceeded by at least 3x.
- `unknown_process_ratio`: attribution coverage diagnostic emitted only when
  unknown process bytes are both at least 100 MiB and at least 25% of window
  traffic. It is `info` when the gap is chronic and `warning` only when the
  ratio materially worsens from baseline. It is never a standalone traffic or
  security anomaly and never becomes `critical` solely because of its ratio.

The median absolute deviation is scaled by 1.4826. A minimum absolute daily margin prevents tiny baselines from generating noisy ratios.

## Interpretation Limits

A case proves that a configured statistical or absolute condition occurred. It does not prove malware, exfiltration, or policy violation. Process names and hosts are local evidence only; inspect counterparties, source addresses, per-connection sizes, and timing before assigning a cause. Compacted raw rows can limit evidence detail while preserving rollup-level findings.

## Policy v4

The candidate runtime generates v4 IDs. Unknown process bytes stay in total usage and attribution diagnostics and never generate named-process alerts. If heartbeat coverage is missing or partial in either
window, confidence is low and critical volume cases become warning. An empty case list
with unverified coverage returns insufficient_data. These are traffic-change signals, not
security classifications. Regenerate v2 and v3 IDs by auditing under v4.
