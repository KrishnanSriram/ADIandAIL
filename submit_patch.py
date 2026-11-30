import json
import os
from datetime import datetime, timedelta, timezone

from azure.ai.documentintelligence import DocumentIntelligenceClient
from azure.ai.documentintelligence.models import AnalyzeBatchDocumentsRequest, AzureBlobContentSource
from azure.core.credentials import AzureKeyCredential
from azure.storage.blob import BlobServiceClient, ContainerSasPermissions, generate_container_sas
from dotenv import load_dotenv

load_dotenv()

SOURCE = "incoming"
TARGET = "extracted"
MODEL = "prebuilt-layout"  # text + tables. Use "prebuilt-read" for text only.
JOB_FILE = "batch_job.json"

storage = BlobServiceClient.from_connection_string(os.environ["AZURE_STORAGE_CONNECTION_STRING"])
adi = DocumentIntelligenceClient(os.environ["AI_ENDPOINT"], AzureKeyCredential(os.environ["AI_KEY"]))


def sas_url(container: str, permission: ContainerSasPermissions) -> str:
    """A link to a container that ADI can use for the next 12 hours."""
    token = generate_container_sas(
        account_name=storage.account_name,
        container_name=container,
        account_key=storage.credential.account_key,
        permission=permission,
        expiry=datetime.now(timezone.utc) + timedelta(hours=12),
    )
    return f"{storage.url}{container}?{token}"


# ADI reads from 'incoming' and writes its results into 'processed' itself.
source_url = sas_url(SOURCE, ContainerSasPermissions(read=True, list=True))
# ADI rejects the result link without 'read' too ("SAS 'read' authorization is missing").
target_url = sas_url(TARGET, ContainerSasPermissions(read=True, write=True, list=True, delete=True))

# ADI answers the submit with a status URL in the 'Operation-Location' header.
# We keep it: it is the plain REST address to check the job (e.g. via APIM).
headers = {}


def keep_headers(response):
    headers.setdefault("status_url", response.http_response.headers.get("Operation-Location"))


def main():
  print(f"Sending every file in '{SOURCE}' to {MODEL} in one batch request...")
  poller = adi.begin_analyze_batch_documents(
      model_id=MODEL,
      body=AnalyzeBatchDocumentsRequest(
          azure_blob_source=AzureBlobContentSource(container_url=source_url),
          result_container_url=target_url,
          overwrite_existing=True,  # re-running replaces old results
      ),
      # Positions in the results count characters the same way Python does.
      # The AI Language step will need this later.
      string_index_type="unicodeCodePoint",
      raw_response_hook=keep_headers,
  )

  status_url = headers["status_url"]
  job = {
      "submitted_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
      "model": MODEL,
      "source": SOURCE,
      "target": TARGET,
      "result_id": status_url.split("?")[0].rsplit("/", 1)[-1],
      "status_url": status_url,                          # for REST / APIM
      "continuation_token": poller.continuation_token(),  # for the Python SDK
  }
  with open(JOB_FILE, "w") as f:
      json.dump(job, f, indent=2)

  print(f"Submitted. Job id: {job['result_id']}")
  print(f"Saved to {JOB_FILE}. Run 'uv run check_batch.py' to see the results.")

if __name__ == "__main__":
    main()