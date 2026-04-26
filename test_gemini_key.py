from google import genai

# Use your confirmed valid key
client = genai.Client(api_key="AIzaSyCnb0nxES8n7pajCCcaZN93cj2WslDKx_M")

# Use the exact Model ID your list() command found
target_model = "gemini-2.5-flash"

try:
    print(f"Testing the identified model: {target_model}...")
    
    response = client.models.generate_content(
        model=target_model,
        contents="Say 'API fully functional!'"
    )
    
    print("--- SUCCESS ---")
    print(f"Gemini 2.5 says: {response.text}")

except Exception as e:
    print("--- Connection Failed ---")
    # Clean error reporting for the 2026 SDK
    if "429" in str(e):
        print("Error: You are hitting the 2.5 Flash rate limit. Wait 60 seconds.")
    else:
        print(f"Error details: {e}")