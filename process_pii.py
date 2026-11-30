import json
import os
from datetime import datetime, timezone

from azure.ai.textanalytics import TextAnalyticsClient
from azure.core.credentials import AzureKeyCredential
from azure.storage.blob import BlobServiceClient
from dotenv import load_dotenv

load_dotenv()

SOURCE = "extracted"
CLEAN = "processed"           # released files
SENSITIVE = "redacted-pci-pii"  # redacted and blocked files

# Payment card and bank data: any of these blocks the whole document.
PCI = ["CreditCardNumber", "EUDebitCardNumber", "InternationalBankingAccountNumber",
       "ABARoutingNumber", "SWIFTCode", "USBankAccountNumber"]

# Personal data: these get masked. Add or remove categories to suit you.
PII = ["Person", "Email", "PhoneNumber", "Address", "USSocialSecurityNumber",
       "USDriversLicenseNumber", "USUKPassportNumber", "USIndividualTaxpayerIdentification",
       "IPAddress"]

storage = BlobServiceClient.from_connection_string(os.environ["AZURE_STORAGE_CONNECTION_STRING"])
language = TextAnalyticsClient(os.environ["AI_ENDPOINT"], AzureKeyCredential(os.environ["AI_KEY"]))


def find_entities(text: str) -> list[dict]:
    """
    Ask AI Language for PII/PCI in the text. Returns each entity's category
    and position. AI Language takes at most 5,120 characters per text and
    5 texts per call, so long documents are sent in pieces.
    """
    pieces, start = [], 0
    while start < len(text):
        end = min(start + 5000, len(text))
        if end < len(text) and text.rfind("\n", start, end) > start:
            end = text.rfind("\n", start, end) + 1  # cut at a line break, never mid-number
        pieces.append((start, text[start:end]))
        start = end

    entities = []
    for i in range(0, len(pieces), 5):
        group = pieces[i:i + 5]
        results = language.recognize_pii_entities(
            [piece for _, piece in group], language="en", categories_filter=PII + PCI
        )
        for (start, _), result in zip(group, results):
            if result.is_error:
                raise RuntimeError(f"AI Language error: {result.error.message}")
            for e in result.entities:
                entities.append({"category": e.category, "offset": start + e.offset,
                                 "length": e.length, "confidence": round(e.confidence_score, 2)})
    return entities


def mask(text: str, entities: list[dict]) -> str:
    # Replace each entity with * of the same length, so positions don't move
    chars = list(text)
    for e in entities:
        for i in range(e["offset"], min(e["offset"] + e["length"], len(chars))):
            if not chars[i].isspace():
                chars[i] = "*"
    return "".join(chars)


def tables_from(analyze: dict, text: str) -> list[dict]:
    """
    Rebuild each table, reading every cell from `text` at the position ADI
    gave it. Passing the masked text gives masked cells.
    """
    tables = []
    for table in analyze.get("tables", []):
        cells = []
        for cell in table["cells"]:
            spans = cell.get("spans", [])
            content = " ".join(text[s["offset"]:s["offset"] + s["length"]] for s in spans)
            cells.append({"row": cell["rowIndex"], "column": cell["columnIndex"],
                          "content": content if spans else cell.get("content", "")})
        tables.append({"rows": table["rowCount"], "columns": table["columnCount"], "cells": cells})
    return tables


def main():
    source = storage.get_container_client(SOURCE)
    names = [b.name for b in source.list_blobs() if b.name.endswith(".ocr.json")]
    print(f"Checking {len(names)} file(s) in '{SOURCE}' for PII and PCI...\n")

    for name in names:
        original = name.removesuffix(".ocr.json")          # e.g. payment_receipt_0004.pdf
        raw = json.loads(source.download_blob(name).readall())
        analyze = raw.get("analyzeResult", raw)             # ADI wraps the result in a status envelope
        content = analyze.get("content", "")

        entities = find_entities(content)
        found = sorted({e["category"] for e in entities})
        pci_found = [c for c in found if c in PCI]

        result = {
            "source_file": original,
            "processed_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "page_count": len(analyze.get("pages", [])),
            "categories_found": found,
            "entity_count": len(entities),
        }
        if pci_found:
            result["action"] = "blocked"
            result["reason"] = "PCI data found: " + ", ".join(pci_found)
        elif entities:
            masked = mask(content, entities)
            result["action"] = "redacted"
            result["content"] = masked
            result["tables"] = tables_from(analyze, masked)
        else:
            result["action"] = "released"
            result["content"] = content
            result["tables"] = tables_from(analyze, content)

        # Clean files go to 'processed'; anything with PII or PCI to 'redacted-pci-pii'.
        target, other = (CLEAN, SENSITIVE) if result["action"] == "released" else (SENSITIVE, CLEAN)
        out_name = f"{original}.json"
        storage.get_blob_client(target, out_name).upload_blob(
            json.dumps(result, indent=2, ensure_ascii=False), overwrite=True
        )
        # If an earlier run put this file in the other container, remove that copy,
        # so each file has exactly one result.
        stale = storage.get_blob_client(other, out_name)
        if stale.exists():
            stale.delete_blob()

        print(f"{result['action']:9} {original:32} -> {target:17} {', '.join(found)}")

    print(f"\nDone. Clean results are in '{CLEAN}', redacted and blocked ones in '{SENSITIVE}'.")


if __name__ == "__main__":
    main()