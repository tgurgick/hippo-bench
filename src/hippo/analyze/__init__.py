"""Analysis and report (SPEC §3.8, §3.13).

Reads grade rows and writes ``results.parquet``, ``cells.parquet``, charts and the
report. Each dev-cycle family, condition and track keeps its own tables and charts;
nothing here sums, averages or ranks across them.
"""
