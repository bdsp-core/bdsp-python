# The bdsp.io API client and the `bdsp` command

For the bdsp.io API v2 (3.2). It uses only Python's standard library (3.9 or later).

## Start

1. On bdsp.io, open **Settings → API** and create a token. It's shown once.
2. `pip install bdsp` (this package), then `bdsp login` and paste the token. It's checked, then saved in
   `~/.config/bdsp/token`, readable by you only. Or set `BDSP_TOKEN`.

## Commands

| Command | What it does |
|---|---|
| `bdsp me` | your account: credentialed or not, signed agreements, the token's expiry |
| `bdsp ls` | releases you can read (`--all` for every release, with access; `--modality EEG`, `-q title`) |
| `bdsp files SLUG VERSION [PATH]` | one folder of a release you can read |
| `bdsp where SLUG VERSION` | where its data are: S3 for your account (with an `aws s3 ls` line), GitHub, the website |
| `bdsp get SLUG VERSION PATH [-o OUT] [-r]` | download a file, or a folder with `-r`, from the website's copy |

Large datasets live in S3, not on the website. Use `bdsp where` and the AWS CLI for those, after setting up cloud
access (Settings → Cloud).

The API allows 120 requests a minute per account. The tool waits when it's told to slow down. `get -r` makes one
request per file, so a folder of thousands of small files takes a while.

## In Python

```python
from bdsp.web import Client
client = Client()
for release in client.releases(accessible=True):
    print(release['slug'], release['version'], release['title'])
print(client.location('hsp', '3.0'))
```

## Tests

`PYTHONPATH=src python -m unittest discover -s tests`. They run against a small fake of the API, with no network.
