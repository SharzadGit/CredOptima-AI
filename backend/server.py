import os
import json
import google.generativeai as genai
from flask import Flask, request, jsonify
from flask_cors import CORS
from dotenv import load_dotenv 

# 1. Load environment variables (API Keys) from a .env file
load_dotenv()

app = Flask(__name__)
CORS(app)

# 2. Configure Gemini AI
# It looks for a file named .env with your key in it
api_key = os.getenv("GEMINI_API_KEY")
if not api_key:
    print("⚠️ WARNING: GEMINI_API_KEY not found in .env file")
else:
    genai.configure(api_key=api_key)

# 3. Load the Dummy Database
try:
    with open('card_database.json', 'r') as f:
        CARD_DATABASE = json.load(f)
    print(f"✅ Loaded {len(CARD_DATABASE)} cards from database.")
except FileNotFoundError:
    print("❌ Error: card_database.json not found.")
    CARD_DATABASE = []

# --- DATA SCHEMA ---
# This is what we want the AI to find out from the user
USER_PROFILE_SCHEMA = {
  "type": "OBJECT",
  "properties": {
    "monthly_dining_spend": { "type": "NUMBER" },
    "monthly_grocery_spend": { "type": "NUMBER" },
    "monthly_online_shopping_spend": { "type": "NUMBER" },
    "monthly_fuel_spend": { "type": "NUMBER" },
    "monthly_utility_spend": { "type": "NUMBER" },
    "monthly_other_spend": { "type": "NUMBER" },
    "annual_domestic_flights": { "type": "NUMBER" },
    "annual_international_flights": { "type": "NUMBER" }
  }
}

# --- SYSTEM PROMPT ---
SYSTEM_PROMPT = """
You are CredOptima, an expert credit card advisor.
Your goal is to collect spending data to populate the User Profile JSON.
1. Look at the conversation history and the current JSON state.
2. Ask *one* clear, friendly question to fill in missing (null) values.
3. Group related questions (e.g., "How much do you spend on dining and groceries?").
4. When ALL fields are filled, output ONLY the text: CALCULATE_NOW
"""

# Store conversation history in memory (for this simple project)
user_sessions = {}

# --- ALGORITHM: The Math Brain ---
def calculate_score(card, profile):
    score = 0
    reasons = []
    
    # 1. Rewards Calculation
    for rule in card.get("reward_rules", []):
        category = rule["category"]
        rate = rule["rate"]
        
        # Get user's spend for this category
        user_spend = profile.get(category, 0) or 0
        
        # Hack for flights: Assume average flight cost if user input is a count
        if "flights" in category and user_spend < 100: 
             user_spend = user_spend * 5000 # Assume ₹5k per flight
        
        # Calculate annual reward value
        if "monthly" in category:
            annual_reward = (user_spend * 12) * rate
        else:
            annual_reward = user_spend * rate
            
        score += annual_reward
        if annual_reward > 0:
            reasons.append(f"Earn ₹{int(annual_reward)} from {category.replace('_', ' ')}")

    # 2. Perks Calculation
    for perk in card.get("perks", []):
        score += perk["value"]
        reasons.append(f"Perk value: ₹{perk['value']} ({perk['type']})")

    # 3. Annual Fee Subtraction
    annual_fee = card["annual_fee"]
    total_annual_spend = (
        (profile.get("monthly_dining_spend", 0) or 0) +
        (profile.get("monthly_grocery_spend", 0) or 0) +
        (profile.get("monthly_online_shopping_spend", 0) or 0) +
        (profile.get("monthly_other_spend", 0) or 0)
    ) * 12
    
    # Check Waiver
    if total_annual_spend >= card["waiver_spend"]:
        reasons.append("Annual fee waived! (Spend criteria met)")
    else:
        score -= annual_fee
        reasons.append(f"Annual fee deduction: -₹{annual_fee}")

    return {
        "id": card["id"],
        "name": card["card_name"],
        "score": int(score),
        "breakdown": reasons
    }

# --- API ENDPOINTS ---

@app.route('/chat', methods=['POST'])
async def chat_endpoint():
    data = request.json
    user_id = data.get("user_id", "guest")
    user_message = data.get("message", "")
    
    # Initialize session if new
    if user_id not in user_sessions:
        user_sessions[user_id] = {} # Empty profile

    current_profile = user_sessions[user_id]

    # Setup Gemini
    model = genai.GenerativeModel(
        model_name='gemini-1.5-flash',
        system_instruction=SYSTEM_PROMPT,
        generation_config=genai.GenerationConfig(
            response_mime_type="application/json",
            response_schema=USER_PROFILE_SCHEMA
        )
    )

    # Build chat history for Gemini
    chat_session = model.start_chat(history=[
        {"role": "user", "parts": [{"text": "Start the interview."}]},
        {"role": "model", "parts": [{"function_call": current_profile}]} # Inject current state
    ])
    
    # Send user message
    try:
        response = chat_session.send_message(user_message)
        
        try:
            # Try to parse as JSON update
            updated_data = json.loads(response.text)
            current_profile.update(updated_data)
            user_sessions[user_id] = current_profile
            
            # Check if complete
            # We check if all keys in our schema are present and not None in the user's profile
            required_keys = USER_PROFILE_SCHEMA["properties"].keys()
            is_complete = all(key in current_profile and current_profile[key] is not None for key in required_keys)
            
            if is_complete:
                return jsonify({
                    "text": "CALCULATE_NOW", 
                    "profile": current_profile,
                    "state": "complete"
                })
            else:
                # Ask Gemini to generate the next question based on the missing fields
                # We use a simple prompt to get just the text question
                question_model = genai.GenerativeModel('gemini-1.5-flash')
                follow_up = question_model.generate_content(
                    f"You are a helpful credit card assistant. The user profile is: {current_profile}. "
                    f"Some fields are null. Ask the user ONE friendly conversational question to get the missing information. "
                    f"Do not output JSON."
                )
                return jsonify({"text": follow_up.text, "state": "incomplete"})

        except json.JSONDecodeError:
            return jsonify({"text": response.text, "state": "incomplete"})

    except Exception as e:
        print(e)
        return jsonify({"text": "I'm having trouble connecting. Try again?", "error": str(e)})

@app.route('/calculate', methods=['POST'])
def calculate_endpoint():
    profile = request.json.get("profile")
    if not profile:
         return jsonify({"error": "No profile provided"}), 400
         
    results = []
    for card in CARD_DATABASE:
        result = calculate_score(card, profile)
        results.append(result)
    
    # Sort by score (High to Low)
    results.sort(key=lambda x: x["score"], reverse=True)
    return jsonify(results)

if __name__ == '__main__':
    app.run(port=5000, debug=True)