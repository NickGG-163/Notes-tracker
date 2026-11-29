"""Configure or inspect the external reminder scheduler without printing secrets."""

import argparse
import asyncio

import httpx
from dotenv import dotenv_values

from notes_tracker.config import PROJECT_DIRECTORY

API_URL = "https://api.cron-job.org"
JOBS = [
    ("Notes tracker reminders",
     "https://api.github.com/repos/NickGG-163/Notes-tracker/actions/workflows/reminders.yml/dispatches",
     1, list(range(0, 60, 5))),
]


def schedule(minutes):
    return {"timezone": "UTC", "expiresAt": 0, "hours": [-1],
            "mdays": [-1], "minutes": minutes, "months": [-1], "wdays": [-1]}


async def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("operation", choices=["status", "configure"])
    args = parser.parse_args()
    values = dotenv_values(PROJECT_DIRECTORY / ".env")
    key = values.get("NOTES_CRON_JOB_API_KEY") or values.get("CRON_JOB_API_KEY")
    if not key:
        raise SystemExit("Add NOTES_CRON_JOB_API_KEY or CRON_JOB_API_KEY to the project .env")
    github_key = values.get("NOTES_GITHUB_SCHEDULER_TOKEN") or values.get("GITHUB_FINE_GRAINE_TOKEN")
    if args.operation == "configure" and not github_key:
        raise SystemExit("Add NOTES_GITHUB_SCHEDULER_TOKEN with Actions write access for Notes-tracker")
    async with httpx.AsyncClient(base_url=API_URL, headers={"Authorization": "Bearer " + key}, timeout=30) as client:
        response = await client.get("/jobs")
        response.raise_for_status()
        existing = response.json()["jobs"]
        for title, path, method, minutes in JOBS:
            url = path
            matches = [job for job in existing if job["title"] == title]
            if len(matches) > 1:
                raise SystemExit("Duplicate scheduler jobs found for " + title)
            job_id = matches[0]["jobId"] if matches else None
            if args.operation == "configure":
                job = {"title": title, "url": url, "enabled": True,
                       "requestMethod": method, "requestTimeout": 30,
                       "saveResponses": True, "schedule": schedule(minutes)}
                if method == 1:
                    job["extendedData"] = {
                        "headers": {"Authorization": "Bearer " + github_key,
                                    "Accept": "application/vnd.github+json",
                                    "X-GitHub-Api-Version": "2022-11-28",
                                    "Content-Type": "application/json"},
                        "body": '{"ref":"main"}'}
                if job_id:
                    response = await client.patch(f"/jobs/{job_id}", json={"job": job})
                else:
                    response = await client.put("/jobs", json={"job": job})
                response.raise_for_status()
                job_id = job_id or response.json()["jobId"]
                print(title, "configured", job_id)
            if job_id:
                response = await client.get(f"/jobs/{job_id}/history")
                response.raise_for_status()
                history = response.json().get("history", [])
                print(title, job_id, [{k: item.get(k) for k in (
                    "datePlanned", "date", "httpStatus", "statusText", "duration"
                )} for item in history[:3]])
            else:
                print(title, "not configured")


if __name__ == "__main__":
    asyncio.run(main())
