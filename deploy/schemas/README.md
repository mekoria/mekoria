# The schemas on mekoria.dev

The `$id` of each JSON Schema is a URL such as
`https://mekoria.dev/spec/v0.1/schema/version.schema.json`. A Cloudflare Worker
with no code serves the files there. The `mekoria` package has its own copies
and never loads these URLs.

## Deploy

Deploy after a change to `spec/schema/`, and after each `spec-v*` tag. You need
an LTS release of Node.js and access to the Cloudflare account that has the
domain. `npm ci` installs [`cf`](https://developers.cloudflare.com/cf/), the
Cloudflare command-line tool, and `npx cf auth login` signs in through a
browser.

```sh
git fetch --tags
cd deploy/schemas
npm ci
npx cf auth login
npm run deploy
```

`npm run deploy -- --dry-run` does everything except the upload, and needs no
sign-in. Check the result of a deployment:

```sh
curl -i https://mekoria.dev/spec/v0.1/schema/common.schema.json
```

`build.sh` takes each published version from its tag, so a later deployment
does not change its files. A version with no tag is a draft, and comes from the
current commit.

## Other pages on the domain

The Worker has the whole of `mekoria.dev` as its custom domain, and every other
path gives 404. For a landing page, give the custom domain to the Worker of that
page, and give this one the route `mekoria.dev/spec/*` instead. Cloudflare uses
a route before a custom domain, so the addresses of the schemas stay the same.
