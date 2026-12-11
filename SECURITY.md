# Security

## Reporting a vulnerability

Please use **Report a vulnerability** on the repository's Security tab rather than a public issue.

## What to know before running ABP

ABP is an early-stage project that started at a hackathon. Run it locally or on a trusted network.

- **Login is off by default.** Without it, anyone who can reach the dashboard can read every report and
  recording, start paid agent sessions and file tickets. Turn it on with `abp serve --login` (see the
  README) before the app is reachable by anyone else.
- **Use HTTPS** for anything beyond your own machine, for example behind a reverse proxy or a tunnel.
  Otherwise passwords and session cookies travel in clear text. The proxy should keep the `Host` header
  (or set `PUBLIC_BASE_URL` to the public address, or logging in is refused) and should overwrite
  `X-Forwarded-For` rather than pass on what the client sent.
- **The customer pages (`/report`, `/hotline`) stay open when login is on.** Anyone who reaches them can
  spend your model and agent credits. `ABP_CUSTOMER_PAGES=0` closes them.
- **The login is deliberately simple:** no roles, so every user can do everything, and no second factor.
  Sessions last 12 hours and end when the server restarts. Repeated wrong passwords lock a user name
  for five minutes, so someone who knows the name can lock that user out on purpose.
- **Customer input is untrusted.** Complaints and recordings reach language models and a browser
  agent that clicks real buttons. Point `SHOP_URL` at a staging copy with disposable data.
- **Auto-fix runs model-written code on your machine.** The model's input includes customer text.
  API keys are removed from that process's environment, but it is **not a sandbox**: it can read
  your files and use the network. It is off unless `FIX_REPO` is set. Use it only with the demo shop,
  ideally in a VM. Pull request bodies quote the customer's complaint.
- **A `/logs` endpoint exposes tracebacks.** Only enable one on staging.
- **There are no upload size or rate limits** apart from slowing down repeated password guesses.
