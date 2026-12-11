# Contributing

Issues and pull requests are welcome.

```bash
uv sync
uv run pytest        # offline: no API keys, no network
uv run abp demo      # dashboard + demo shop with a simulated agent
```

- Code lives in `src/abp/`. `pipeline/` has one module per stage.
- The bugs in `src/abp/shop/app.py` are planted on purpose. Please don't fix them.
- Add a test for any change in behaviour. Tests must not call real services.
- Never commit `.env`, `runs/` or recordings of real customers.
- If you change agent prompts or verdict logic, say whether you re-ran ABP-Bench
  (`scripts/abp_bench.py`, needs an H API key) and what the counts were.

Good places to start are listed under "Use it on your own app" in the README.

Contributions are accepted under the Apache License 2.0, as described in section 5 of the licence.
