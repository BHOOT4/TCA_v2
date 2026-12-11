import os
import json
import urllib.request
import urllib.error

ACCOUNT_ID = os.environ.get("CF_ACCOUNT_ID")
API_TOKEN = os.environ.get("CF_API_TOKEN")

MODEL = "@cf/google/gemma-4-26b-a4b-it"

if not ACCOUNT_ID or not API_TOKEN:
    raise SystemExit("ERROR: GitHub secrets missing.")

url = (
    "https://api.cloudflare.com/client/v4/accounts/"
    f"{ACCOUNT_ID}/ai/run/{MODEL}"
)

payload = {
    "messages": [
        {
            "role": "system",
            "content": (
                "You are an educational content generator "
                "for UPSC, SSC and Banking exams. "
                "Provide concise and factual answers."
            )
        },
        {
            "role": "user",
            "content": (
                "Explain the role of RBI in exactly "
                "5 short numbered points. "
                "Do not include any introduction."
            )
        }
    ],
    "max_completion_tokens": 1024,
    "temperature": 0.1,
    "chat_template_kwargs": {
        "enable_thinking": False
    }
}

request = urllib.request.Request(
    url,
    data=json.dumps(payload).encode("utf-8"),
    headers={
        "Authorization": f"Bearer {API_TOKEN}",
        "Content-Type": "application/json"
    },
    method="POST"
)

print("Connecting to Cloudflare Workers AI...")
print("Model:", MODEL)

try:
    with urllib.request.urlopen(
        request, timeout=120
    ) as response:
        data = json.load(response)

except urllib.error.HTTPError as error:
    print("HTTP Error:", error.code)
    print(error.read().decode())
    raise SystemExit(1)

except (urllib.error.URLError, TimeoutError) as error:
    print("Connection error:", error)
    raise SystemExit(1)

if not data.get("success"):
    print(data.get("errors"))
    raise SystemExit(1)

result = data.get("result", {})

if result.get("choices"):
    answer = result["choices"][0]["message"]["content"]
else:
    answer = result.get("response", "")

if not answer or not answer.strip():
    raise SystemExit("ERROR: Empty AI response.")

print("\n===== AI RESPONSE =====\n")
print(answer)

print("\n===== TOKEN USAGE =====\n")
print(json.dumps(result.get("usage", {}), indent=2))

print("\nCONNECTION SUCCESSFUL")
