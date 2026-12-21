# google-service-ip-ranges

A small Docker-based tool that builds a firewall list of the IP ranges used by **Google's own APIs and services**, and refreshes it once a day.

Google publishes two lists:

- [`goog.json`](https://www.gstatic.com/ipranges/goog.json): all IP ranges Google makes available to users on the internet.
- [`cloud.json`](https://www.gstatic.com/ipranges/cloud.json): the external ranges Google Cloud gives to its customers.

Google's documentation describes the ranges of Google APIs and services as the complete list minus the customer-usable ranges, and publishes a Python script that computes this with `netaddr`. This tool does the same subtraction (`netaddr.IPSet(goog) - netaddr.IPSet(cloud)`) and serves the result as one plain-text file that firewalls can pull.

Because the Google Cloud customer ranges are removed, the list does not cover servers that other people run on Google Cloud.

- One file, one CIDR per line, IPv4 first, then IPv6.
- Refreshed once a day.
- If a download fails, a list is invalid or empty, or the result is empty, the existing file is kept and the error is recorded.

## Architecture

```
            internet (www.gstatic.com)
                     |
            +--------v--------+
            |      sync       |  goog.json - cloud.json -> lists/google-service-ip-ranges.txt (daily)
            +--------+--------+
                     |  data volume (read-only for nginx)
            +--------v--------+
            |      nginx      |<-- https://SERVER:1819/google-service-ip-ranges.txt
            |      TLS        |    https://SERVER:1819/status.json
            +-----------------+
```

| Service | Role | Exposed |
|---|---|---|
| `sync` | Downloads both lists, computes the difference, writes the list and the status file | No (outbound internet only) |
| `nginx` | HTTPS; serves `google-service-ip-ranges.txt` and `status.json` read-only | Yes, a single port |

## Installation

Requirements: `git`, and Docker Engine with the Compose plugin (see Docker's [installation guide for Ubuntu](https://docs.docker.com/engine/install/ubuntu/)).

```bash
git clone https://github.com/k0zzi/google-service-ip-ranges.git
cd google-service-ip-ranges
cp .env.example .env
nano .env            # set CERT_IP to the address of this server
docker compose up -d --build
```

`CERT_IP` is the address of **this server**, the one you put into the firewall's list URL (for example `https://192.168.2.20:1819/google-service-ip-ranges.txt` means `CERT_IP=192.168.2.20`). The certificate is generated for this address on first start; if it is wrong or empty, the firewall rejects the certificate.

The first sync runs right after start. Then:

- **List:** `https://SERVER_IP:1819/google-service-ip-ranges.txt`
- **Status:** `https://SERVER_IP:1819/status.json`

On first start two things are generated in the `certs/` folder: a CA (`ca.crt`, `ca.key`) and a server certificate signed by that CA (`server.crt`, `server.key`) with a subject alternative name (SAN). Set `CERT_IP` (and, if you use a DNS name, `CERT_CN`) in `.env` **before the first start**.

To use your own certificate instead, put `server.crt` and `server.key` into `certs/` before the first start (no CA is created then).

To renew the server certificate (it is valid for 825 days) or to change `CERT_CN`/`CERT_IP`, delete `certs/server.crt` and `certs/server.key` and run `docker compose restart nginx`. The existing CA signs the new certificate, so nothing changes on the firewalls.

### Trusting the CA on the firewall

The firewall validates the server certificate when it pulls the list, so it must trust the CA. Install **`certs/ca.crt`** (the CA certificate only; never `ca.key` or `server.key`) on the firewall:

- **OPNsense:** *System -> Trust -> Authorities -> Add* (method: *Import an existing Certificate Authority*), paste the contents of `ca.crt` (certificate data only; leave the private key empty).

You can check the certificate from any machine that has `ca.crt`:

```bash
curl --cacert ca.crt https://SERVER_IP:1819/status.json
```

## List format

`google-service-ip-ranges.txt` is plain text with one network per line in CIDR notation, IPv4 networks first, then IPv6. There are no comments or headers.

```
8.8.4.0/24
8.8.8.0/24
...
2001:4860::/32
...
```

`status.json` shows the result of the last run:

| Field | Meaning |
|---|---|
| `ok` | `true` if the last run succeeded |
| `error` | Reason of the last failure, `null` on success |
| `last_attempt` | Time the last run started |
| `last_success` | Time the list was last built successfully |
| `changed` | Whether the last successful run changed the list |
| `entries`, `ipv4`, `ipv6` | Number of networks in the list |
| `goog_prefixes`, `cloud_prefixes` | Number of prefixes in the two source lists |
| `skipped_entries` | Entries in the source lists without an `ipv4Prefix` or `ipv6Prefix` (skipped, as in Google's script) |
| `goog_sync_token`, `cloud_sync_token` | `syncToken` values of the source lists |

## Configuration (`.env`)

| Variable | Description | Default |
|---|---|---|
| `HTTPS_PORT` | Published port | `1819` |
| `SYNC_INTERVAL_MINUTES` | Update interval (minutes) | `1440` |
| `HEALTH_MAX_AGE_MINUTES` | `sync` becomes "unhealthy" if the last successful sync is older than this | `1560` |
| `CERT_CN` | Common name and DNS name (SAN) of the generated server certificate | `google-service-ip-ranges` |
| `CERT_IP` | Comma-separated IP addresses (SAN) the firewall uses to reach the server | empty |
| `TZ` | Time zone of the containers | `Europe/Istanbul` |
| `HTTPS_PROXY`, `NO_PROXY` | Corporate proxy, if one is required | - |

## Connecting a firewall

### OPNsense

- Create a **URL Table (IPs)** alias under *Firewall -> Aliases* with the list URL as content and a refresh frequency of 1 day. The alias accepts IPv4 and IPv6 entries in the same file.
- The firewall must trust the CA (see "Trusting the CA on the firewall").
- Check the result with `pfctl -t ALIAS_NAME -T show | wc -l`.
- A typical use is a pass rule that uses the alias as destination, placed above a rule that blocks addresses added by an automated response, so that Google's own services are never blocked by it.

## Operation

```bash
docker compose ps                 # service state (sync: healthy/unhealthy)
docker compose logs -f sync       # sync log
docker compose logs nginx         # access log, setup errors
git pull && docker compose up -d --build              # update
```

- The health state of `sync` looks at the age of `last_success` in `status.json`. Failed runs update `last_attempt` and `error` but not `last_success`, so repeated failures turn the service "unhealthy" after `HEALTH_MAX_AGE_MINUTES`.
- The list and the status file live in the `data` volume. If it is deleted, the next run builds the list again.

## Security notes

- Only `/google-service-ip-ranges.txt` and `/status.json` are served; every other path returns 404. Only GET and HEAD requests are accepted.
- The content is public data published by Google; there is no password or IP restriction.
- `certs/ca.key` signs the server certificate. Keep it on this server only and never copy it to a firewall; only `ca.crt` is distributed.
- Docker publishes the port through its own firewall rules, so host firewall tools such as `ufw` do not filter it (Docker documentation, "Packet filtering and firewalls").
- Containers run as a non-root user (nginx workers run as the `nginx` user).
- The sync service uses the Python standard library and one package, `netaddr` (the library Google's own script uses), pinned in `sync/requirements.txt`.

## Troubleshooting

| Symptom | Likely cause |
|---|---|
| `nginx` does not start | Look for an `[setup] ERROR` line in `docker compose logs nginx` (invalid `CERT_CN` or `CERT_IP`). |
| `google-service-ip-ranges.txt` returns 404 | The first sync has not finished yet, or it failed. Check `status.json` and `docker compose logs sync`. |
| `status.json` shows `"ok": false` | Read `error`: a download failed, a list was invalid or empty, or the result was empty. The existing list is kept; the next run tries again. |
| `sync` unhealthy | No successful run within `HEALTH_MAX_AGE_MINUTES`. Check outbound HTTPS access to `www.gstatic.com` (proxy, DNS, firewall). |
| The firewall reports a certificate error when pulling the list | Either the firewall does not trust `ca.crt`, or the address in the list URL is not in the certificate (`CERT_IP`/`CERT_CN`). Check with `openssl x509 -in certs/server.crt -noout -ext subjectAltName`, then delete `certs/server.crt` and `certs/server.key` and restart nginx. |

## Development

The tests cover the subtraction, the validation of the source lists, the download over HTTP against a local test server, and the failure cases:

```bash
pip install pytest -r sync/requirements.txt
pytest sync
```

## Source

- Data: Google, [`goog.json`](https://www.gstatic.com/ipranges/goog.json) and [`cloud.json`](https://www.gstatic.com/ipranges/cloud.json).
- Method: Google Cloud documentation, [Outbound IP addresses for App Engine services](https://docs.cloud.google.com/appengine/docs/legacy/standard/php/outbound-ip-addresses), and [Obtain Google IP address ranges](https://support.google.com/a/answer/10026322).

This project is unofficial and is not affiliated with Google.

## License

The code is released under the [MIT License](LICENSE). The data it downloads comes from Google and is subject to Google's own terms.
