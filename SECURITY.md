# Security

## Reporting a vulnerability

Please use **Report a vulnerability** on the repository's Security tab rather than a public issue.

## What to know before running ABP

ABP is an early-stage project that started at a hackathon. Run it locally or on a trusted network.

- **There is no authentication.** Anyone who can reach the dashboard can read every report and
  recording, start paid agent sessions and file tickets. The customer pages (`/report`, `/hotline`)
  are served by the same app, so do not expose it to the internet or to real customers.
- **Customer input is untrusted.** Complaints and recordings reach language models and a browser
  agent that clicks real buttons. Point `SHOP_URL` at a staging copy with disposable data.
- **Auto-fix runs model-written code on your machine.** The model's input includes customer text.
  API keys are removed from that process's environment, but it is **not a sandbox**: it can read
  your files and use the network. It is off unless `FIX_REPO` is set. Use it only with the demo shop,
  ideally in a VM. Pull request bodies quote the customer's complaint.
- **A `/logs` endpoint exposes tracebacks.** Only enable one on staging.
- **There are no upload size or rate limits.**
