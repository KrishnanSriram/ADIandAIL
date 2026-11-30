import json
import os
from urllib.parse import unquote

from azure.ai.documentintelligence import DocumentIntelligenceClient
from azure.core.credentials import AzureKeyCredential
from dotenv import load_dotenv

load_dotenv()

JOB_FILE = "batch_job.json"

with open(JOB_FILE) as f:
    job = json.load(f)

adi = DocumentIntelligenceClient(os.environ["AI_ENDPOINT"], AzureKeyCredential(os.environ["AI_KEY"]))


def blob_name(url: str, container: str) -> str:
    """'https://.../incoming/a.pdf?sig=...' -> 'a.pdf'"""
    return unquote(url.split("?")[0].split(f"/{container}/", 1)[-1])


def main():
  print(f"Checking job {job['result_id']} (submitted {job['submitted_at']})...")
  poller = adi.get_analyze_batch_result(job["continuation_token"])

  while not poller.done():
      print("  still running...")
      poller.wait(30)
  result = poller.result()

  print(f"\nDone: {result.succeeded_count} succeeded, "
        f"{result.failed_count} failed, {result.skipped_count} skipped\n")

  # The batch can "succeed" while single files fail, so check each one.
  for doc in result.details or []:
      name = blob_name(doc.source_url, job["source"])
      if doc.status == "succeeded":
          print(f"OK      {name}  ->  {job['target']}/{blob_name(doc.result_url, job['target'])}")
      else:
          reason = doc.error.message if doc.error else doc.status
          print(f"FAILED  {name}: {reason}")

if __name__ == "__main__":
    main()