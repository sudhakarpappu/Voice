import os
from dotenv import load_dotenv
from openai import OpenAI

load_dotenv()
OPENROUTER_KEY = os.getenv("OPENROUTER_API_KEY")

print("--- OpenRouter Automated Free Routing Verification ---")
print(f"Key loaded successfully: {'Yes' if OPENROUTER_KEY else 'No'}")

if not OPENROUTER_KEY:
    print("[ERROR] OPENROUTER_API_KEY is missing from your .env file!")
    exit()

try:
    # Standard client routing configuration
    client = OpenAI(
        base_url="https://openrouter.ai/api/v1",
        api_key=OPENROUTER_KEY,
    )
    
    print("Testing connection using the dynamic 'openrouter/free' pool matrix...")
    response = client.chat.completions.create(
        model="openrouter/free", # <-- Dynamically checks open routing paths
        messages=[
            {
                "role": "user",
                "content": "Hello! Confirm if you receive this message by replying exactly with 'OpenRouter Router is active!'"
            }
        ]
    )
    
    print("\n[SUCCESS] Response received from the backend free pool:")
    print(f"=====\n{response.choices[0].message.content.strip()}\n=====")

except Exception as e:
    print("\n[FAILURE] Connection routing failed:")
    print(e)