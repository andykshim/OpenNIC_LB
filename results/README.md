# Vivado results (text reports copied from the Windows build folder, 2026-12-05)

- final/      re-placed full build (timing clean) — source of the report's numbers
  - lb_reports/  per-plugin slack, CDC, check_timing, util by stage (scripts/lb_reports.tcl)
- build2/     full build #2, default directives (axis_aclk -0.621); power report used for the +0.17 W estimate
- stock/      stock shell baseline (p2p plugin)
- ooc2/       plugin-only OOC run #2 (cascade_height fix)

Checkpoints (.dcp) stay on Windows: X:\reimpl\open_nic_shell_routed.dcp (final),
X:\open-nic-shell\build\au55c_lb\...\impl_1\ (build #2; deleted by the next -rebuild 1).
