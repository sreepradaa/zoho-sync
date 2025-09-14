import requests
import json
import time
from typing import List, Dict, Any
import logging
from datetime import datetime
import re
import io
import signal
import sys

# --- Zoho CRM Configuration ---
ZOHO_CLIENT_ID = "1000.8IW0MOI6ABOCQDLA5FDUUWXWJKSAAS"
ZOHO_CLIENT_SECRET = "f0d37beccc745ac310755268fbfe9ada8f19bf0ef9"
ZOHO_REFRESH_TOKEN = "1000.6655db60f17657950b3223b0933d84b4.70984bf481a0e6fc39ff883845f68ed2"
ZOHO_ACCOUNTS_URL = "https://accounts.zoho.in"
ZOHO_API_URL = "https://www.zohoapis.in"


# --- Logging Configuration ---
logging.basicConfig(level=logging.INFO, format="%(asctime)s - %(levelname)s - %(funcName)s:%(lineno)d - %(message)s", handlers=[logging.FileHandler("whatsapp_fetcher.log", encoding='utf-8'), logging.StreamHandler(sys.stdout)])
if sys.stdout.encoding != 'utf-8':
    if hasattr(sys.stdout, 'buffer'):
        sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding='utf-8')
logger = logging.getLogger(__name__)


# --- Vyapar Configuration ---
VYAPAR_API_TOKEN = "13350|45efA2LQ8jTEqRZiRJFQNqx3twciOnZydKjKqpVz69e8f347"
VYAPAR_PHONE_NUMBER_ID = "737192689475724"
VYAPAR_LIMIT = 50
MAX_MESSAGES_PER_SUBSCRIBER = 150
REQUEST_TIMEOUT = 20
RATE_LIMIT_DELAY = 0.5

shutdown_flag = False

def signal_handler(signum, frame):
    global shutdown_flag
    logger.info("Shutdown signal received...")
    shutdown_flag = True
signal.signal(signal.SIGINT, signal_handler)


class ZohoAPI:
    def __init__(self, client_id, client_secret, refresh_token):
        self.client_id, self.client_secret, self.refresh_token = client_id, client_secret, refresh_token
        self.access_token, self.token_expiry_time = None, time.time()
        self.session = requests.Session()

    def _get_access_token(self):
        if time.time() < self.token_expiry_time:
            return self.access_token
        logger.info("Access token expired. Requesting a new one...")
        url = f"{ZOHO_ACCOUNTS_URL}/oauth/v2/token"
        params = {"refresh_token": self.refresh_token, "client_id": self.client_id, "client_secret": self.client_secret, "grant_type": "refresh_token"}
        response = self.session.post(url, params=params)
        response.raise_for_status()
        data = response.json()
        if "access_token" not in data: raise Exception(f"Could not get new access token from Zoho: {data}")
        self.access_token = data["access_token"]
        self.token_expiry_time = time.time() + data.get("expires_in", 3600) - 300
        logger.info("Successfully obtained new access token.")
        return self.access_token

    def search_contact_by_phone(self, phone_number: str) -> str | None:
        access_token = self._get_access_token()
        headers = {"Authorization": f"Zoho-oauthtoken {access_token}"}
        url = f"{ZOHO_API_URL}/crm/v3/Contacts/search"
        params = {"phone": phone_number}
        try:
            response = self.session.get(url, headers=headers, params=params)
            if response.status_code == 204: return None
            response.raise_for_status()
            if not response.text: return None
            data = response.json()
            if "data" in data and data["data"]:
                contact_id = data["data"][0]["id"]
                logger.info(f"Found Contact ID: {contact_id} for phone: {phone_number}")
                return contact_id
            return None
        except Exception:
            logger.warning(f"Could not find contact for phone: {phone_number}")
            return None

    def insert_records(self, module_api_name: str, records_data: List[Dict]):
        if not records_data: return
        access_token = self._get_access_token()
        headers = {"Authorization": f"Zoho-oauthtoken {access_token}"}
        url = f"{ZOHO_API_URL}/crm/v3/{module_api_name}"
        body = {"data": records_data}
        try:
            response = self.session.post(url, headers=headers, json=body)
            response.raise_for_status()
            logger.info(f"Successfully inserted {len(records_data)} records into {module_api_name}.")
        except requests.exceptions.HTTPError as e:
            logger.error(f"Error inserting records into {module_api_name}: {e.response.text}")

    # <<< CHANGE 1 of 2: Using the correct API Name "Name" to get existing IDs >>>
    def get_existing_message_ids(self, contact_id: str) -> set:
        access_token = self._get_access_token()
        headers = {"Authorization": f"Zoho-oauthtoken {access_token}"}
        url = f"{ZOHO_API_URL}/crm/v3/coql"
        query_text = f"select Name from WhatsApp_Messages where Related_Contact_or_lead.id = {contact_id}"
        query = {"select_query": query_text}
        
        existing_ids = set()
        try:
            response = self.session.post(url, headers=headers, json=query)
            response.raise_for_status()
            data = response.json()
            if "data" in data:
                for record in data["data"]:
                    if record.get("Name"):
                        existing_ids.add(record["Name"])
            logger.info(f"Found {len(existing_ids)} existing messages for contact {contact_id}")
            return existing_ids
        except requests.exceptions.HTTPError as e:
            logger.error(f"Could not fetch existing message IDs for contact {contact_id}: {e.response.text}")
            return existing_ids
        except Exception as e:
            logger.error(f"An unexpected error occurred while fetching message IDs: {e}")
            return existing_ids


class WhatsAppFetcher:
    def __init__(self):
        self.session = requests.Session()
        self.base_url = "https://vyaparautomation.com/api/v1/whatsapp"
    def format_phone_number(self, phone: str) -> str:
        if not phone: return ""
        cleaned = re.sub(r"[^\d]", "", str(phone).strip())
        return cleaned
    def extract_message_text(self, mc: Any) -> str:
        if not mc: return ""
        try:
            d = json.loads(mc) if isinstance(mc, str) else mc
            if not isinstance(d, dict): return str(d)
            t = []
            if 'text' in d and isinstance(d.get('text'), dict) and 'body' in d['text']: t.append(d['text']['body'].strip())
            if 'entry' in d and isinstance(d.get('entry'), list) and d['entry']:
                c = d['entry'][0].get('changes', [])
                if c:
                    m = c[0].get('value', {}).get('messages', [])
                    if m and 'button' in m[0]: t.append(m[0]['button'].get('text', '').strip())
            if 'components' in d and isinstance(d.get('components'), list):
                for comp in d['components']:
                    if comp.get('type','').upper()=='BODY' and 'text' in comp: t.append(comp['text'].strip())
                    elif comp.get('type','').upper()=='CAROUSEL' and 'cards' in comp:
                        for card in comp.get('cards',[]):
                            for card_c in card.get('components',[]):
                                if card_c.get('type','').upper()=='BODY' and 'text' in card_c: t.append(f"[Card]: {card_c['text'].strip()}")
            if t: return " | ".join(t)
            return "[Unsupported Message Type]"
        except Exception: return "[Error Parsing Message]"
    def determine_sender(self, sf: str) -> str:
        sl = str(sf or "").lower().strip()
        if sl in ["user", "customer", "client", "contact"]: return "customer"
        return "business"
    def fetch_subscribers(self) -> List[Dict]:
        subs, offset = [], 0
        logger.info("Starting to fetch subscribers...")
        while not shutdown_flag:
            url, p = f"{self.base_url}/subscriber/list", {"apiToken": VYAPAR_API_TOKEN, "phone_number_id": VYAPAR_PHONE_NUMBER_ID, "limit": VYAPAR_LIMIT, "offset": offset}
            try:
                r = self.session.get(url, params=p, timeout=REQUEST_TIMEOUT)
                r.raise_for_status()
                data = r.json()
                b = data.get("message", [])
                if not b or data.get("status") != "1": break
                subs.extend(b)
                logger.info(f"Fetched {len(b)} subscribers (total: {len(subs)})")
                offset += len(b)
                time.sleep(RATE_LIMIT_DELAY)
            except Exception as e:
                logger.error(f"Subscriber fetch failed: {e}"); break
        logger.info(f"Total subscribers fetched: {len(subs)}")
        return subs
    def fetch_subscriber_messages(self, s: Dict) -> List[Dict]:
        phone, s_name = s.get("chat_id", ""), s.get("first_name", "Unknown")
        if not phone: return []
        fp = self.format_phone_number(phone)
        messages, offset, fetched_count = [], 0, 0
        while fetched_count < MAX_MESSAGES_PER_SUBSCRIBER and not shutdown_flag:
            url, params = f"{self.base_url}/get/conversation", {"apiToken":VYAPAR_API_TOKEN,"phone_number_id":VYAPAR_PHONE_NUMBER_ID,"phone_number":phone,"limit":VYAPAR_LIMIT,"offset":offset}
            try:
                r = self.session.get(url, params=params, timeout=REQUEST_TIMEOUT)
                r.raise_for_status()
                data = r.json()
                if data.get("status") != "1" or not isinstance(data.get("message"), str): break
                chats_dict = json.loads(data["message"])
                if not isinstance(chats_dict, dict) or not chats_dict: break
                batch_messages = []
                for item in chats_dict.values():
                    if not isinstance(item,dict): continue
                    msg_text = self.extract_message_text(item.get("message_content"))
                    if not msg_text.strip(): continue
                    batch_messages.append({
                        "message_id": item.get("wa_message_id"),
                        "subscriber_name":s_name.strip(),
                        "phone_number":fp,
                        "sender":self.determine_sender(item.get("sender","unknown")),
                        "message":msg_text.strip(),
                        "time":item.get("conversation_time","")
                    })
                if not batch_messages: break
                messages.extend(batch_messages); fetched_count += len(batch_messages); offset += VYAPAR_LIMIT; time.sleep(RATE_LIMIT_DELAY)
            except Exception as e:
                logger.error(f"Error fetching messages for {fp}: {e}"); break
        logger.info(f"Fetched {len(messages)} total messages for {s_name}")
        return messages

def main():
    zoho_client = ZohoAPI(ZOHO_CLIENT_ID, ZOHO_CLIENT_SECRET, ZOHO_REFRESH_TOKEN)
    vyapar_fetcher = WhatsAppFetcher()
    logger.info("=== WhatsApp to Zoho CRM Sync Started ===")
    
    subscribers = vyapar_fetcher.fetch_subscribers()
    if not subscribers:
        logger.error("No subscribers found! Exiting."); return
    
    for i, subscriber in enumerate(subscribers):
        if shutdown_flag: break
        
        s_name = subscriber.get("first_name", "Unknown") or "Unknown"
        phone = vyapar_fetcher.format_phone_number(subscriber.get("chat_id", ""))
        logger.info(f"--- Processing {i+1}/{len(subscribers)}: {s_name.strip()} ({phone}) ---")

        contact_id = zoho_client.search_contact_by_phone(phone)

        if contact_id:
            existing_message_ids = zoho_client.get_existing_message_ids(contact_id)
            all_messages = vyapar_fetcher.fetch_subscriber_messages(subscriber)
            
            new_messages_to_insert = []
            for msg in all_messages:
                if msg.get("message_id") and msg["message_id"] not in existing_message_ids:
                    new_messages_to_insert.append(msg)

            if new_messages_to_insert:
                logger.info(f"Found {len(new_messages_to_insert)} new messages to sync.")
                zoho_payload = []
                for msg in new_messages_to_insert:
                    try:
                        dt_obj = datetime.strptime(msg["time"], "%Y-%m-%d %H:%M:%S")
                        iso_ts = dt_obj.isoformat() + "Z"
                    except (ValueError, TypeError):
                        iso_ts = datetime.now().isoformat() + "Z"

                    # <<< CHANGE 2 of 2: Using the 'Name' field for the unique ID >>>
                    zoho_payload.append({
                        "Name": msg["message_id"], # The API name for your Message ID field
                        "Message_Body": msg["message"],
                        "Direction": msg["sender"].capitalize(),
                        "Timestamp": iso_ts,
                        "Related_Contact_or_lead": {"id": contact_id}
                    })
                zoho_client.insert_records("WhatsApp_Messages", zoho_payload)
            else:
                logger.info("No new messages to sync for this contact.")
        else:
            logger.warning(f"Contact not found for {phone}. Creating a new Lead.")
            lead_payload = {
                "Last_Name": s_name if s_name.strip() else phone,
                "Phone": phone,
                "Lead_Source": "WhatsApp"
            }
            zoho_client.insert_records("Leads", [lead_payload])

    logger.info("=== Sync Process Completed Successfully ===")

if __name__ == "__main__":
    main()