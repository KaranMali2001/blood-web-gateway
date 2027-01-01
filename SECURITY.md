# Security

## Report a problem

Report it privately on GitHub: open the repository's **Security and quality** tab and choose **Report a vulnerability** ([how it works](https://docs.github.com/en/code-security/how-tos/report-and-fix-vulnerabilities/report-privately)). Never describe a vulnerability in an issue or a pull request.

Say what an attacker can do, how to repeat it and which commit you used. Leave real keys and tokens out.

This is a personal project, so there is no promised response time. Only the newest commit gets fixes.

## What to know

- Blood's cryptography and TLS, which protect your provider keys on their way, are [unaudited](https://github.com/anomalyco/blood/releases/tag/v0.0.29). Use keys that you can replace.
- The gateway listens only on `127.0.0.1` and asks for a token. A program that runs as your user can read that token and your keys.
- Page text comes from strangers. Replies mark it as data, but the gateway cannot stop an agent from following instructions in it.

[docs/architecture.md](docs/architecture.md#safety) describes the protections.
