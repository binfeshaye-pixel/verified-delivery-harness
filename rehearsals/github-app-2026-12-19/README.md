# GitHub App: set-up, key probes and publication (2026-12-19)

The harness's own GitHub identity is the GitHub App `verified-delivery-harness` (App ID 6301284), owned by and
installed only on the organisation `verified-delivery-products` (made by the project's bot account, not a person's
account). Repository permissions: Administration, Contents and Issues, read and write; Metadata read (mandatory);
no organisation or account permissions; webhook off. The private key is kept outside this repository, readable
only by the student's Windows user (`*.pem` is in `.gitignore`); it was never opened or printed.

## Key probes in the image (test container from the image with the `ghsigner` user, a throwaway key and then the real one)

| probe | result |
|---|---|
| key file | `/opt/ghapp/key.pem`, owner `ghsigner`, mode 0400, folder 0700 |
| the harness user reads it (`cat`) | denied |
| the builder user reads it | denied |
| the harness asks `ghsigner` to `cat` it | refused by sudo |
| the harness asks `ghsigner` to export it (`openssl rsa -in`) | refused by sudo |
| the allowed command with one more argument (`-out /tmp/k`) | refused by sudo |
| the builder asks `ghsigner` for a signature | refused by sudo |
| the harness signs the App's JWT through `ghsigner` | works (3-part JWT) |
| installation token with the real key, before installing the App | HTTP 404 on the installation (signature accepted) |
| after installing | token minted; `GET /orgs/verified-delivery-products` 200 |

## Publication of the earlier products (`tools/publish_github.py --products`, private)

`publish_report.json` (first run) and `publish_report_rerun.json` (second run). Four repositories were made in the
organisation, private at first; after the scan below the student approved, and they were made public on 2026-12-19
at about 16:57 UTC (each answers an anonymous request with 200). All 26 RELEASES.md commits are on GitHub
with the same ids, each under the release tag `<product id>-v<n>` (checked through the API: `commits/<sha>` and
the tags list, 26/26). 26 issues (one per product and order), each closed with one comment naming the commit
and saying it was published after the run. The second run pushed nothing and opened no issue and no comment.

Before any publication was made public, the full history of each repository (every blob, commit and tag) was
scanned for API keys and tokens (`sk-ant-`, `whsec_`, `ghp_`, `gho_`, `ghs_`, `github_pat_`), private-key blocks,
e-mail addresses and local user paths: no hit. Every commit's author and committer is `delivery-harness[bot]`.

## Tests

`python -B tools/github_app_check.py`: 21/21 (JWT signature verified with the public key, token cached, repository
and issue made once, close with the commit, fallback left open, commit message names the issue and run, token only
in `GIT_CONFIG_*`, GitHub down / slow / git server hanging, publish twice without duplicates, checks refused
without `--runs-ended`). The existing suites still pass: `tools/blind_fixes_check.py` 24/24,
`checks/halden2_replay.py` 213/213.
