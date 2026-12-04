# AWS European Sovereign Cloud (ESC): Service-Katalog

## Woher die Daten kommen

Der ESC-Tab entsteht bei jedem Lauf der Lambda (monatlich am 1. um 00:00 UTC und bei jedem Deploy) direkt aus dem Abschnitt "Product guides & references" auf [docs.aws.eu](https://docs.aws.eu/). Pro Service werden Name, Kategorie, Beschreibung und der Link zur Service-Doku übernommen (`load_esc_catalog` in `lambda_handler.py`).

- Ein Service, der in mehreren Karten steht, bekommt die spezifische Karte, nicht eine übergreifende wie "Serverless" (`_WEAK_DOC_CARDS`).
- Die angezeigte Kategorie kommt, wie auf allen Tabs, aus der globalen AWS-Doku (`apply_categories`).
- Falsche Links auf docs.aws.eu werden in `_ESC_LINK_OVERRIDES` korrigiert. Links, die 404 liefern, entfernt die Link-Prüfung (`prune_services`).
- Dieselbe Liste steuert den Schalter "Show ESC Only" auf den globalen Tabs. Abweichende Namen stehen in `_ESC_NAME_ALIASES`.

## Fallback

Schlägt der Abruf fehl, nutzt die Lambda `esc_services.json`:

```json
{
  "updated": "YYYY-MM-DD",
  "metadata": {"last_updated": "YYYY-MM-DD", "total_services": 102, "...": "..."},
  "services": [
    {"name": "AWS Lambda", "category": "Compute", "link": "https://docs.aws.eu/lambda/...", "desc": "..."}
  ],
  "regions": {
    "available": ["eusc-de-east-1"],
    "planned": ["Belgium (Sovereign Local Zone)", "Netherlands (Sovereign Local Zone)", "Portugal (Sovereign Local Zone)"]
  }
}
```

Ist `updated` älter als 30 Tage, schreibt die Lambda eine Warnung ins Log.

## Fallback aktualisieren

```bash
python3 debug/update_fallbacks.py   # schreibt esc_services.json und docs_categories.json
python3 -m pytest tests
cd debug && python3 test_local.py --source esc
```

Das Skript lässt den Block `regions` unverändert. Die Regionen pflegst du von Hand: Sie stehen nicht auf docs.aws.eu und werden im Regionen-Panel des ESC-Tabs angezeigt.

## Fehlersuche

- CloudWatch-Logs der Lambda: `Fetched N ESC services dynamically` oder `Using fallback ESC service list`
- Entfernte Kacheln: `Removed <Name>: <Grund>`
- Lokal testen: `cd debug && python3 test_local.py --source esc`
