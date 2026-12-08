# Deploy to Weeny Cloud

The Weeny Cloud template serves a notebook as an interactive, read-only web
app using `marimo run`. It runs on your VM and starts with a demo notebook at a
private HTTPS address.

## Deploy

[![Deploy on Weeny Cloud](../../_static/deploy-on-weeny-cloud.svg)](https://weeny.cloud/deploy/marimo)

To serve your own notebook, connect to the VM over SSH, replace
`/data/marimo/notebook/app.py` with your notebook, and run `weeny restart marimo`.
If your notebook imports additional packages, use a container image with those
packages installed. See the [Weeny Cloud recipe](https://weeny.cloud/recipes/marimo)
for setup details.
