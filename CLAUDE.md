# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Project Overview

AWS Periodic Table generates an HTML "Periodic Table of Amazon Web Services" by scraping service information from AWS. The project creates a Lambda function that runs monthly to regenerate the table and upload it to an S3 bucket. All images and the font are embedded as base64 to ensure self-contained HTML (no third-party requests, e.g. no Google Fonts).

## Commands

### Local Development

```bash
# Install dependencies into periodic/lib/ (required before first local run)
cd periodic && pip install -r requirements.txt -t lib/ && cd ..

# Run the periodic table generator locally (outputs test_*.html in project root)
cd debug
python3 test_local.py --source directory  # Directory API (default)
python3 test_local.py --source scrape      # Web scraping
python3 test_local.py --source esc         # ESC filtered version

# Generate base64 images from img/ directory
cd periodic
python3 create_base64_images.py
```

### AWS Deployment

```bash
# Prerequisites: AWS CLI configured, deploy.config created from example:
cp deploy.config.example deploy.config  # then edit with your values

# Setup buckets (one-time, use your actual values):
./setup-buckets.sh -l your-lambda-bucket -w your-domain.com -r eu-central-1

# Deploy with configuration from deploy.config
./deploy.sh

# Override individual parameters:
./deploy.sh -r us-east-1 -l my-lambda-bucket -b my-website-bucket

# Force redeployment (useful when no changes detected):
./deploy.sh -f

# Deployment without Lambda invocation (manual invocation later):
./deploy.sh -n

# View Lambda logs:
aws logs tail /aws/lambda/<stack-name> --region $REGION --follow  # log group kept 90 days
```

### Environment Variables

Configure these on the Lambda function via AWS Console or CLI:

- `bucket`: S3 bucket name for output (required)
- `key`: Main output file name (default: `index.html`)
- `PERIODIC_DATA_SOURCE`: Data source selection (`scrape` | `directory` | `esc` | `merged`); default and fallback `directory`

### Infrastructure

```bash
# Build Lambda deployment package locally
cd infrastructure
./build.sh <region> <lambda-bucket> <stack-name> <output-bucket> <output-key>

# CloudFront setup (optional):
./infrastructure/setup-cloudfront.sh <region> <stack-name> <bucket-name> <certificate-arn> <domain>
./infrastructure/setup-dns.sh <region> <stack-name> <domain> <hosted-zone-id>
```

## Architecture

### Data Sources

The Lambda function generates four HTML files from different data sources:

1. **`index_scrape.html`**: AWS Global services via web scraping from `aws.amazon.com/products/`
2. **`index_directory.html`**: AWS Global services via AWS Directory API
3. **`index_esc.html`**: AWS European Sovereign Cloud services (filtered from Directory API)
4. **`index.html`**: Default source, determined by `PERIODIC_DATA_SOURCE` environment variable (`directory` if unset)

Each source creates a tab in the UI allowing users to switch between views. The `merged` source currently behaves identically to `directory`.

### Data Source Implementation

**Directory API** (`get_data_from_directory`):

- Uses AWS products directory endpoint
- Services are auto-categorized via tags (`aws-technology-categories` > `aws-tech-category` > `badge`)
- Returns ~300 services with descriptions and links
- Primary data source for Global and ESC views

**Web Scraping** (`get_data_from_scrape`):

- Scrapes `https://aws.amazon.com/products/` navigation structure
- Legacy source, maintained for consistency
- Parses JSON from globalNav script tag

**ESC catalog** (`get_data_from_esc`):

- Builds tiles directly from the "Product guides & references" section of `https://docs.aws.eu/` (`load_esc_catalog`): name, category, per-service docs link, description. Not filtered from the Directory API, because many ESC services are missing there
- Falls back to `periodic/esc_services.json` (same entry format) if dynamic fetch fails
- Catalog is cached in `_ESC_CATALOG` — loaded once per Lambda execution
- `load_esc_services()` (names only) feeds the "Show ESC Only" filter on the global tabs; name mismatches go into `_ESC_NAME_ALIASES`

### Service Symbol Generation

The `create_symbol` function generates two-letter service symbols:

1. Uses reserved symbols for known services (e.g., EC2 → "Ec2", S3 → "S3")
2. Combines first letter of words for custom names (e.g., "Simple Storage Service" → "Ss")
3. Falls back to single letters for short names, then synthetic pairs

Reserved symbols are maintained in `lambda_handler.py` `reserved_symbols` dictionary. Symbols are unique per tab; generated symbols never take a reserved one.

### Data Quality Rules

- **Categories**: every source maps its category names, slugs and headings onto `CANONICAL_CATEGORIES` via `_CATEGORY_SYNONYMS`. Each canonical category has a fixed color, so it looks the same on every tab. An unknown category logs `WARNING: unknown category` — add it to `_CATEGORY_SYNONYMS`
- **One category per service on every tab**: `apply_categories` takes the category from the global AWS docs landing page (`load_docs_categories`, docs.aws.amazon.com; snapshot `periodic/docs_categories.json` as fallback). Services the docs do not list keep their source category; `_CATEGORY_OVERRIDES` fixes those that are wrong there (Graviton). On the docs pages a specific card wins over cross-cutting ones (`_WEAK_DOC_CARDS`, e.g. "Serverless"). Directory API items without a docs entry use their badge first (`directory_category`)
- **Programs & offerings** (MAP, EBA, Buy with AWS, ...): listed in `PROGRAMS`, shown in the gray `Programs & Offerings` category (always last) with dashed tiles (`.Service.Program`). The ESC tab shows none, as docs.aws.eu lists none
- **Missing services**: the Directory tab also gets the programs and services that only the scraped nav or docs.aws.eu list (`add_missing_services`); docs.aws.eu links become docs.aws.amazon.com links
- **Non-services** (features, instance types, docs pages, umbrella duplicates): listed in `NON_SERVICES` and skipped in all sources
- **Discontinued services**: listed in `DISCONTINUED` (with evidence) and skipped in all sources
- **Link check**: every run resolves all tile links (`resolve_links`) and `prune_services` removes tiles whose page is gone (404/410, redirect to the aws.amazon.com home page) or redirects to another tile's page (merged or renamed). Moved pages get their new link. Network errors, 403 and 5xx remove nothing; if more than `MAX_PRUNE_SHARE` (15%) of a tab would go, nothing is removed. Removals are logged as `Removed <name>: <reason>`; links that could not be resolved as `unresolved <name> <url>: <error>` (counted before moved links are rewritten, as the new URL was never checked)
- **Renamed services**: `_RENAMED` maps the old name to the current one (DevOps Agent -> AWS Ops Agent)
- **Service history** (`history.html`, `periodic/history.py`): each run diffs the Directory and ESC tabs against `history.json` in the website bucket. New tiles and tiles the link check removed (with the tile their page redirects to as successor) count at once; a tile that is only missing counts as removed in a run at least `CONFIRM_DAYS` (7) later, and a removed tile that comes back counts as new only then (retries and deploys run the Lambda the same day). Tiles our own lists filter out (`is_non_service`) leave no entry. More removals than `MAX_PRUNE_SHARE` on a tab: `WARNING: history change too large`, nothing recorded; still so 7 days later, it becomes the new baseline. History errors log `WARNING: history ...` and never fail the run. Curated status/successor/evidence per service: `periodic/history_notes.json` (evidence required)
- **Duplicates**: deduped per tab by `service_key` (no AWS/Amazon prefix, no trailing parenthetical); `match_key` also bridges abbreviations (EC2 = Elastic Compute Cloud). Directory API featured cards (`hp=fa`) and untagged cards lose the dedupe (`order_directory_items`)
- **Prefixes**: `_KNOWN_PREFIXES` is learned from Directory API titles (directory runs first in `lambda_handler`) and wins over the prefix in a scraped title (the nav says "AWS EMR"). Unknown prefix stays empty, never a guessed "AWS"
- **ESC links**: wrong links on docs.aws.eu are fixed in `_ESC_LINK_OVERRIDES`
- **Failed runs**: the run fails (and the CloudWatch alarm mails, stack parameter `AlarmEmail` / `ALARM_EMAIL` in `deploy.config`) instead of publishing a degraded page when: the Directory API returns fewer than `MIN_DIRECTORY_ITEMS`, the scrape finds fewer than `MIN_SCRAPE_SERVICES`, the ESC catalog and its fallback are empty, an S3 upload fails (`publish_html` uploads and invalidates the rest first), the CloudFront invalidation fails, or the PWA assets fail to upload. A second schedule (`ProductScraperFreshnessCheck`, 2nd at 06:00 UTC, only with `AlarmEmail`) invokes the Lambda with `{"check": "freshness"}`; `check_freshness` fails if `index.html` is older than `MAX_PAGE_AGE` (2 days), so a run that never started also mails
- **Offline fallbacks**: refresh `periodic/esc_services.json` and `periodic/docs_categories.json` with `python3 debug/update_fallbacks.py`
- Tests: `python3 -m pytest tests`

### Periodic Table Grid Layout

`compute_positions` maps services to CSS grid coordinates using two hardcoded layout matrices:

- `vlayout` (9×19): vertical fill pattern for the upper rows (mirrors real periodic table shape — sparse top rows, dense middle)
- `hlayout` (3×19): horizontal fill for the lanthanide/actinide-style bottom rows

Services across all categories are assigned grid positions sequentially. If service count exceeds the predefined layout, extra rows are appended at 19 columns wide. `periodic['grid_rows']` is computed and passed to the template so CSS `grid-template-rows` matches actual content.

### Template Context

The mustache templates receive these key variables:

- `categories[].services[]` — service objects with `name`, `full_name`, `desc` (tile tooltip), `symbol`, `row`, `column`, `color`, `link`, `long`, `reallong`
- `grid_rows` — total row count for CSS grid
- `data_sources[]` — tab metadata (filename, label, active flag)
- `show_esc_filter` — true for scrape/directory tabs (enables JS ESC highlight toggle)
- `esc_services_json` — JSON array of ESC service names for client-side filtering
- `global_regions` / `esc_regions` — region lists for the collapsible region panels. Global: `load_global_regions` reads the public SSM parameters `/aws/service/global-infrastructure/regions` (incl. GovCloud and China, without ESC; snapshot `GLOBAL_REGIONS_FALLBACK`). ESC: `load_esc_regions` from the `regions` block of `esc_services.json`; the announced Local Zones (Belgium, Netherlands, Portugal, per aws.eu) have no codes, never invent one
- `logo_data_uri`, `favicon_data_uri`, `font_data_uri` — base64 embedded logo (400 px WebP), favicon and Yanone Kaffeesatz font (`periodic/fonts/`)

### Deployment Flow

1. `deploy.sh` installs Python dependencies to `periodic/lib/`
2. CloudFormation template (`infrastructure/template.yaml`) is packaged to S3
3. Stack deploys Lambda function with execution role
4. Lambda function runs monthly on the 1st at 00:00 UTC via CloudWatch Events (`cron(0 0 1 * ? *)`); logs go to the stack's own log group `/aws/lambda/<stack-name>` (90 days retention)
5. Generated HTML files are uploaded to S3 and compressed with Gzip
6. CloudFront cache is invalidated by the Lambda itself on every run (also the monthly one) if the stack parameter `CloudFrontId` is set; `deploy.sh` passes `CLOUDFRONT_ID` and also invalidates. The role gets `cloudfront:CreateInvalidation` only for that distribution
7. CloudFront access logs (standard logging v2, JSON): the Lambda stack creates the bucket `<stack>-cloudfront-logs-<account>` in eu-central-1 (with `CloudFrontId`, 30-day lifecycle, output `AccessLogBucketName`); the `awsperiodictable-cloudfront` stack in us-east-1 (`infrastructure/cloudfront.yaml`, parameter `LogBucketName`) delivers to it. Deploy the Lambda stack first. `RecordFields` include `c-ip` (covered by the site's privacy policy, server log files) but leave out `x-forwarded-for`, `c-port` and cookies: add no personal field without asking. Objects land under `AWSLogs/<account>/CloudFront/<distribution>/yyyy/MM/dd/`

### IAM Constraints

The Lambda execution role (`infrastructure/template.yaml`) only grants S3 `PutObject` to the files below plus `manifest.json`, `sw.js`, `icon-*.png`, `history.html`, `history.json`, `GetObject` on `${Bucket}/${Key}` (freshness check, only with `AlarmEmail`) and on `history.json`, `ListBucket` on the website bucket (a missing `history.json` reads as NoSuchKey, not AccessDenied; a `s3:prefix` condition would never match GetObject), and `ssm:GetParametersByPath`/`GetParameters` on the public region parameters:

- `${Bucket}/${Key}` (the main index.html)
- `${Bucket}/index_*.html` (the per-source files)

Adding new output file patterns requires updating the IAM policy in the CloudFormation template and the WAF rule `OnlyServedPaths` in `infrastructure/cloudfront.yaml` (it blocks every other path with 403, also the Lambda state `history.json`; test `test_waf_blocks_every_path_the_site_does_not_serve`). `CustomErrorResponses` turn every 403/404 into `index.html` with status 404 (no soft 404, scanners stay 4xx in the access log statistics).

### Output Structure

Lambda generates HTML with embedded:

- Base64 images (logo, favicon) in `base64_images.py`
- OpenGraph meta tags (`opengraph.mustache`)
- Twitter card meta tags (`twitter.mustache`)
- Google-specific meta tags (`google.mustache`)

The main template is `periodic/base_template.mustache`, which includes:

- `periodic/opengraph.mustache` - Social media cards
- `periodic/twitter.mustache` - Twitter card styles
- `periodic/google.mustache` - Google search optimization

## Development Notes

- All images must be placed in `periodic/img/` and then encoded via `create_base64_images.py`
- Template changes should be tested locally first using `test_local.py`
- The ESC service list is automatically updated monthly by the Lambda function
- Lambda timeout is 300 seconds and memory 256 MB; a run takes about 57 seconds and 151 MB, most of it the link check
- S3 buckets require proper IAM policies for Lambda write access and CloudFront OAI read access
- `output/` directory contains generated HTML files and is gitignored
- Frontend rules (`tests/test_frontend.py`): category colors need 4.5:1 contrast on black tiles; `#f86b00` only in `theme-color` (text/backgrounds use `#c15300`); no external requests (font embedded, CSP `font-src data:`); `LOGO_SIZE` in `create_base64_images.py` must match the `<img width height>` in the template; the mobile tab bar is a fixed 2-column grid (flex-wrap caused layout shift while loading)

## Verifying Changes

- `curl -s --compressed '<url>'`: S3 serves gzip, so without `--compressed` a grep on the live page finds nothing. Quote URLs that contain `?` (zsh glob)
- The service worker (`sw.js`) loads pages network-first with the original request (a `fetch` init would reset the Referer to `sw.js`); pages are `max-age=0`, so every page view and tab switch reaches the access log, mostly as 304. Its install precache carries Referer `/sw.js` and `access_log_stats.py` does not count it as a page view and serves its cache only offline; icons and `manifest.json` stay cache-first. A browser that still runs an older `sw.js` shows the old page once: test live with a new query string and a fresh browser context
- Lighthouse flags contrast under `#q=...`: the dimmed non-matching tiles are intentional; audit without a hash
- Local Lighthouse reports 404 for `sw.js` and `manifest.json` (not generated locally): ignore that Best Practices failure
- Lambda log: `aws logs tail /aws/lambda/<stack-name> --since 10m --format short | grep -E 'WARNING|unresolved|Removed|Traceback|REPORT'`
- Test the freshness check by hand: `aws lambda invoke --function-name <fn> --cli-binary-format raw-in-base64-out --payload '{"check": "freshness"}' out.json`
