# AWS Periodic Table

Generate an HTML "Periodic Table of Amazon Web Services" by scraping service information from AWS. This project creates a Lambda function that runs monthly to regenerate the table and upload it to an S3 bucket.

Inspired by [aws-periodic-table](https://github.com/Dad-0ps/aws-periodic-table) by Jerry Hargrove (2019). The original stopped working when AWS rebuilt its products page; this version was rebuilt from it.

## Features

- **Multiple Data Sources**: 
  - Web scraping from AWS products page
  - AWS Directory API integration
  - AWS European Sovereign Cloud catalog from docs.aws.eu
- **Automatic Categorization**: Services grouped into canonical categories with fixed colors across all tabs
- **Responsive Design**: Mobile-friendly periodic table layout
- **Category Filter**: Click legend entries to focus on categories, shareable via URL
- **Programs & Offerings**: Programs (MAP, EBA, ...) shown separately with dashed tiles
- **Social Media Cards**: OpenGraph and Twitter card support
- **Self-contained HTML**: logo, favicon and font are embedded as base64; the page makes no third-party requests (no Google Fonts)
- **CloudFront Distribution**: Optional CDN setup with custom domain support

## Filtering & Sharing

- **Search**: the search field dims every tile whose name, full name, symbol or tooltip description does not contain the text (e.g. `kafka` finds MSK, `sql` finds Athena). Works on all tabs and together with the other filters.
- **Tooltips**: hovering a tile shows the full service name and its description.
- **Category filter**: click a category in the legend to highlight it; click more to combine them. "Show all" resets. Tiles of other categories are dimmed, the grid never reflows.
- **Show ESC Only** (Scrape and Directory tabs): highlights services available in the AWS European Sovereign Cloud. Works together with the category filter.
- **Shareable links**: the current filter lives in the URL fragment, e.g. `https://awsperiodictable.com/index_directory.html#cat=Compute,Storage&esc=1&q=db`. Opening the link restores the view. The selection is kept when switching tabs; `esc=1` only applies on tabs that have the toggle.
- **Small screens** (< 1024 px): the legend moves into a collapsible "Filter by category" bar above the grid; its summary shows how many categories are selected.

## Project Structure

```
aws-periodic-table/
├── periodic/                      # Lambda function code
│   ├── lambda_handler.py         # Main Lambda handler
│   ├── base_template.mustache    # HTML template (structure, styling, filter JS)
│   ├── esc_services.json         # ESC catalog fallback
│   ├── docs_categories.json      # Category per service from the AWS docs (fallback)
│   ├── opengraph.mustache        # OpenGraph meta tags
│   ├── google.mustache           # Google-specific meta tags
│   ├── twitter.mustache          # Twitter card meta tags
│   ├── base64_images.py          # Base64-encoded images
│   ├── create_base64_images.py   # Script to generate base64 images
│   ├── requirements.txt          # Python dependencies
│   ├── img/                      # Source images
│   └── lib/                      # Vendored dependencies
├── infrastructure/               # CloudFormation templates
│   ├── template.yaml            # Main Lambda stack
│   ├── cloudfront.yaml          # CloudFront distribution
│   ├── route53.yaml             # DNS configuration
│   ├── build.sh                 # Deployment script
│   ├── setup-cloudfront.sh      # CloudFront setup
│   ├── setup-dns.sh             # DNS setup
│   └── configure-s3-website.sh  # S3 website configuration
├── debug/                        # Development and testing utilities
│   ├── test_local.py            # Local testing script
│   ├── update_fallbacks.py      # Refresh esc_services.json and docs_categories.json
│   ├── fetch_all_services.py    # Fetch from Price List API
│   ├── fetch_products_directory.py  # Fetch from Directory API
│   ├── check_all_services.py    # Service validation
│   ├── debug_scrape.py          # Debug web scraping
│   └── extract_json.py          # Extract JSON data
├── tests/                        # Data quality tests (pytest)
└── output/                       # Generated HTML files (gitignored)
```

## Quick Start

### Prerequisites

- AWS CLI configured with appropriate credentials
- Python 3.9+
- An S3 bucket for the Lambda deployment package
- An S3 bucket for the generated HTML output

### Deployment

Das Projekt enthält ein einfaches Deployment-Script mit Konfigurationsdatei:

**1. S3 Buckets erstellen (einmalig):**

Die Buckets werden **NICHT** automatisch erstellt. Verwende das Setup-Script:

```bash
./setup-buckets.sh -l aws-periodic-lambda-staging -w awsperiodictable.com -r eu-central-1
```

Das Script erstellt:
- **Lambda Bucket** (PRIVAT) - für Lambda ZIP-Dateien mit Encryption & Versioning
- **Website Bucket** (PRIVAT) - für HTML-Dateien, nur CloudFront kann zugreifen
  - Lambda kann schreiben
  - CloudFront kann lesen (via OAI)
  - KEINE öffentliche Policy

**2. Konfiguration erstellen:**
```bash
# Beispiel-Konfiguration kopieren
cp deploy.config.example deploy.config

# Eigene Werte eintragen (Bucket-Namen vom Setup-Script verwenden)
nano deploy.config  # oder ein anderer Editor
```

**3. Deployment ausführen:**
```bash
# Einfaches Deployment (verwendet deploy.config)
./deploy.sh

# Mit Force-Flag (nützlich bei "No changes to deploy")
./deploy.sh -f

# Deployment ohne Lambda-Ausführung
./deploy.sh -n
```

**Konfigurationsdatei (`deploy.config`)**:
```bash
REGION="eu-central-1"
LAMBDA_BUCKET="your-lambda-staging-bucket"
STACK_NAME="aws-periodic-table"
OUTPUT_BUCKET="your-website-bucket.com"
OUTPUT_KEY="index.html"
CLOUDFRONT_ID="YOUR_DISTRIBUTION_ID"
```

**Optionale Command-Line Parameter** (überschreiben deploy.config):
- `-r, --region REGION`: AWS Region
- `-l, --lambda-bucket BUCKET`: S3 Bucket für CloudFormation Package Staging
- `-s, --stack-name NAME`: CloudFormation Stack Name
- `-b, --output-bucket BUCKET`: S3 Bucket für die generierten HTML-Dateien
- `-k, --output-key KEY`: Output-Dateiname
- `-c, --cloudfront-id ID`: CloudFront Distribution ID
- `-i, --invoke`: Lambda nach Deployment ausführen (Standard: true)
- `-n, --no-invoke`: Lambda nicht ausführen
- `-f, --force`: Erzwinge Redeployment auch ohne Änderungen
- `-h, --help`: Zeige Hilfe

**Beispiele**:
```bash
# Standard-Deployment (verwendet deploy.config)
./deploy.sh

# Override einzelne Werte
./deploy.sh -r us-east-1

# Force Redeployment
./deploy.sh -f

# Deployment ohne Lambda-Ausführung
./deploy.sh -n
```

**Das Script führt folgende Schritte aus**:
1. ✓ Lädt Konfiguration aus `deploy.config`
2. ✓ Validiert AWS Credentials
3. ✓ Installiert Python Dependencies automatisch
4. ✓ Paketiert das CloudFormation Template
5. ✓ Deployt den Stack
6. ✓ Zeigt Lambda-Funktionsdetails an
7. ✓ Führt Lambda aus (Standard) um HTML-Dateien zu generieren
8. ✓ Invalidiert CloudFront Cache (wenn konfiguriert)

**Alternative: Manuelles Deployment**:
```bash
cd periodic
pip install -r requirements.txt -t lib/
cd ..
./infrastructure/build.sh <region> <lambda-bucket> <stack-name> <output-bucket> <output-key>
```

### Environment Variables

Configure these on the Lambda function:

- `bucket`: S3 bucket name for output (required)
- `key`: Main output file name (default: `index.html`)
- `cloudfront_id`: CloudFront distribution to invalidate after each run (set by the stack)
- `PERIODIC_DATA_SOURCE`: Data source selection
  - `scrape`: Web scraping
  - `directory`: AWS Directory API (default; most complete global tab)
  - `esc`: AWS European Sovereign Cloud catalog (docs.aws.eu)
  - `merged`: currently identical to `directory`

## Data Sources

### 1. Web Scraping (Legacy)
Scrapes the AWS products page navigation structure. This is the original implementation.

```bash
# Test locally
cd debug
python3 test_local.py --source scrape
```

### 2. Directory API
Uses the public AWS products directory endpoint (one request, `size=500`). Features, docs pages, duplicates and discontinued services are skipped. Programs and services that only the scraped navigation or docs.aws.eu list (e.g. FSx for NetApp ONTAP, AWS Signer, AWS AppConfig) are added, because the API misses them; docs.aws.eu entries get their docs.aws.amazon.com link.

```bash
# Test locally with Directory API
cd debug
python3 test_local.py --source directory

# Or use environment variables
PERIODIC_DATA_SOURCE=directory python3 test_local.py
```

### 3. AWS European Sovereign Cloud (ESC)
Builds the tiles directly from the "Product guides & references" section of [docs.aws.eu](https://docs.aws.eu/): name, category, description and a link to the service docs. It does not filter the Directory API, because many ESC services are missing there.

```bash
# Test locally with ESC
cd debug
python3 test_local.py --source esc

# Or use environment variables
PERIODIC_DATA_SOURCE=esc python3 test_local.py
```

The catalog is fetched on every Lambda run. If the fetch fails, `periodic/esc_services.json` is used as fallback. The same list feeds the "Show ESC Only" toggle on the global tabs.

### 4. Fetch Utilities

Fetch services from the AWS Price List API:
```bash
cd debug
python3 fetch_all_services.py
# Outputs: all_aws_services.json
```

Fetch from the AWS Directory API:
```bash
python3 fetch_products_directory.py
# Outputs: products_services.json
```

Merge both sources:
```bash
python3 fetch_products_directory.py --merge
# Outputs: merged_all_aws_services.json
```

## Local Testing

The `test_local.py` script generates HTML locally without deploying:

```bash
cd debug

# Test with Directory API (recommended)
python3 test_local.py --source directory

# Test with web scraping
python3 test_local.py --source scrape

# Test the ESC tab
python3 test_local.py --source esc
```

Open `output.html` in the project root in your browser to preview the table.

Run the tests:

```bash
python3 -m pytest tests
```

## CloudFront Setup (Optional)

Set up a CloudFront distribution with custom domain:

```bash
# 1. Configure S3 bucket for website hosting
./infrastructure/configure-s3-website.sh <bucket-name> <region>

# 2. Create CloudFront distribution
./infrastructure/setup-cloudfront.sh <region> <stack-name> <bucket-name> <certificate-arn> <domain-name>

# 3. Configure DNS
./infrastructure/setup-dns.sh <region> <stack-name> <domain-name> <hosted-zone-id>
```

## Output Files

The Lambda function generates four versions:

1. `index.html` - Main file (uses default PERIODIC_DATA_SOURCE)
2. `index_scrape.html` - AWS Global (Web scraping version)
3. `index_directory.html` - AWS Global (Directory API version)
4. `index_esc.html` - AWS European Sovereign Cloud (docs.aws.eu catalog)

All versions include tab navigation to switch between different data sources.

## Service Categorization

A service has the same category on every tab: the category the global AWS documentation ([docs.aws.amazon.com](https://docs.aws.amazon.com/)) files it under. A service listed in several docs categories gets the specific one, not a cross-cutting one such as "Serverless". The categories are fetched on every run; `periodic/docs_categories.json` is the fallback.

Services the docs do not list keep the category of their source (for the Directory API: the card badge, then the tags). `_CATEGORY_OVERRIDES` fixes the few that are wrong there, e.g. Graviton (a processor family) under Compute.

All names map onto a fixed list of canonical categories (`CANONICAL_CATEGORIES` in `periodic/lambda_handler.py`). Each category has a fixed color, so it looks the same on every tab. Unknown names log `WARNING: unknown category` and need an entry in `_CATEGORY_SYNONYMS`.

Programs and offerings (MAP, EBA, Buy with AWS, ...) are not services. They are listed in `PROGRAMS` and shown last, in the gray "Programs & Offerings" category with dashed tiles. The ESC tab shows none, as docs.aws.eu lists none.

## Data Quality Checks on Every Run

- **Link check**: every tile link is requested. A tile is removed if its page is gone (404/410, or a redirect to the aws.amazon.com home page) or redirects to another tile's page (service merged or renamed, e.g. AWS Security Agent into AWS Continuum). Moved pages get their new link. Network errors, 403 and 5xx remove nothing, and if more than 15% of a tab would go, nothing is removed. The log lists every removal as `Removed <name>: <reason>`.
- **Discontinued services** are listed in `DISCONTINUED`, with the evidence (end-of-support notice or removed product page).
- **Failed runs**: the run fails instead of publishing a degraded page if a source returns far too little (Directory API, scraped nav, ESC catalog), an S3 upload fails (the other files are still uploaded and invalidated), the CloudFront invalidation fails, or the PWA files fail to upload. Set `ALARM_EMAIL` in `deploy.config` to get an e-mail when a run fails (confirm the subscription mail from AWS after the deploy). With the alarm, a check on the 2nd of each month at 06:00 UTC fails, and mails, if `index.html` was not rewritten in the last two days: it catches a monthly run that never started.

## Development

### Adding New Images

1. Place image files in `periodic/img/`
2. Run the base64 encoder:
```bash
cd periodic
python3 create_base64_images.py
```
3. This updates `base64_images.py` with the new images and the font from `periodic/fonts/` (the logo is resized to a 400 px WebP)

### Modifying Templates

- `base_template.mustache` - HTML structure, styling and filter JavaScript
- `opengraph.mustache` - OpenGraph meta tags
- `twitter.mustache` - Twitter card meta tags
- `google.mustache` - Google-specific meta tags

## Scheduled Execution

The Lambda function runs monthly on the 1st at 00:00 UTC via CloudWatch Events (`cron(0 0 1 * ? *)`). After uploading, the Lambda invalidates the HTML files in CloudFront, like `deploy.sh`, if the stack parameter `CloudFrontId` is set (`deploy.sh` passes `CLOUDFRONT_ID` from `deploy.config`). The schedule can be modified in `infrastructure/template.yaml`.

## Troubleshooting

### Test Lambda locally
```bash
cd debug
python3 test_local.py --source directory
```

### Check service data
```bash
python3 debug/check_all_services.py
```

### Debug web scraping
```bash
python3 debug/debug_scrape.py
```

### View Lambda logs
```bash
aws logs tail /aws/lambda/<stack-name> --follow  # kept 90 days
