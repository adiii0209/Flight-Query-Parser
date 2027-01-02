import json
import os

import requests

QUERY_SYSTEM_URL = os.getenv("QUERY_SYSTEM_URL")
QUERY_API_KEY = os.getenv("QUERY_API_KEY")


def _build_processing_url() -> str | None:
    if not QUERY_SYSTEM_URL:
        return None

    normalized_url = QUERY_SYSTEM_URL.strip().rstrip("/")
    return f"{normalized_url}/processing"


def _auth_headers() -> dict:
    return {
        "Authorization": f"Bearer {QUERY_API_KEY}",
        "Content-Type": "application/json",
    }


def notify_processing_batch(batch_id: str, ticket_count: int, label: str = "") -> bool:
    processing_url = _build_processing_url()
    payload = {
        "batch_id": batch_id,
        "ticket_count": ticket_count,
        "source": "email",
        "label": label or "",
    }

    print(f"Sending processing batch to: {processing_url}")
    print(f"Batch data:\n{json.dumps(payload, indent=2)}")

    try:
        response = requests.post(
            processing_url,
            json=payload,
            headers=_auth_headers(),
            timeout=15,
        )
        response.raise_for_status()

        try:
            result = response.json()
            print("Processing batch sent successfully")
            print(json.dumps(result, indent=2))
        except ValueError:
            print("Processing batch sent successfully")
            print(response.text)

        return True

    except requests.exceptions.Timeout:
        print("Processing batch timeout")
        return False

    except requests.exceptions.HTTPError as e:
        print("Processing batch HTTP Error:", e)
        print("Response:", response.text)
        return False

    except Exception as e:
        print("Processing batch failed:", str(e))
        return False


def notify_processing_failed(batch_id: str) -> bool:
    """Clear the dashboard's processing pill when an email produces no ticket."""
    processing_url = _build_processing_url()
    try:
        requests.post(
            processing_url,
            json={"batch_id": batch_id, "status": "failed"},
            headers=_auth_headers(),
            timeout=15,
        ).raise_for_status()
        return True
    except Exception as e:
        print("Processing failure notice failed:", str(e))
        return False


def send_to_query_system(ticket_data: dict) -> bool:
    print(f"Sending ticket to: {QUERY_SYSTEM_URL}")
    print(f"Data:\n{json.dumps(ticket_data, indent=2)}")

    try:
        response = requests.post(
            QUERY_SYSTEM_URL,
            json=ticket_data,
            headers=_auth_headers(),
            timeout=15,
        )
        response.raise_for_status()

        try:
            result = response.json()
            print("Sent successfully")
            print(json.dumps(result, indent=2))
        except ValueError:
            print("Sent successfully")
            print(response.text)

        return True

    except requests.exceptions.Timeout:
        print("Timeout")
        return False

    except requests.exceptions.HTTPError as e:
        print("HTTP Error:", e)
        print("Response:", response.text)
        return False

    except Exception as e:
        print("Failed:", str(e))
        return False
