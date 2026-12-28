# LinkedIn post (draft)

Edit freely; the numbers are measured and linked from the project README.

---

Bad data rarely crashes a pipeline. It just makes the dashboard quietly wrong.

I built **Pactline**, an open-source project that turns the agreement between a data producer
and its consumers into an executable **data contract**, and enforces it in three places:

🔒 **In CI**: a pull request that breaks a contract is blocked unless it is versioned and
approved. 30 of 30 seeded breaking changes were caught.

🧪 **At ingestion**: every batch is checked in a single DuckDB pass. Bad rows go to quarantine
with the reason; good rows continue. 5 million rows against 78 rules in 95 seconds, on an 8 GB
laptop.

📈 **In production**: freshness and volume SLAs, anomaly detection, incidents with their blast
radius, and alerts. 13 of 13 injected data faults were detected.

After a fix, quarantined rows are replayed and land exactly once.

A few things I learned:
• Test your own engine against an independent one. Mine agrees with the Data Contract CLI on
  56 of 56 verdicts.
• An LLM summary is only useful if you can check it. Every claim must cite run metadata, or it
  is not shown. My local model reached 89.6% grounded claims against a 90% target, and I report
  that miss as it is. Worked examples per check kind later took it to 96.0%.
• Measure the impact honestly. Skipping enforcement made a downstream maintenance model worse by
  about 1%. Small, and that is the real number.

Everything runs locally at $0, on public NASA turbofan data and synthetic records.

▶️ Live demo: https://pactline-mtqdd45que9rvpn3tacjn3.streamlit.app/
💻 Code: https://github.com/ppohare26/pactline

#DataEngineering #DataQuality #DataContracts #DuckDB #Python #OpenSource
