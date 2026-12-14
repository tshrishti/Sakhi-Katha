"""User-facing message catalogue. Money maths and ledger text stay language-neutral."""
import json
import pathlib

LANGUAGE_CONFIG = json.loads((pathlib.Path(__file__).parent / "language_config.json").read_text(encoding="utf-8"))
LANGUAGE_ALIASES = dict(LANGUAGE_CONFIG["aliases"])
LANGUAGE_CODES = [item["code"] for item in LANGUAGE_CONFIG["languages"]]
LANGS = {"1": "en", "2": "hi", "3": "hing", "4": "bn", "5": "ta"}
LANGS.update({item["code"]: item["code"] for item in LANGUAGE_CONFIG["languages"]})
LANGS.update(LANGUAGE_ALIASES)
LANGS.update({"hing": "hing", "hinglish": "hi"})
LANGS.update({"hi": "hi", "hindi": "hi", "en": "en", "english": "en"})
STAGE_NAMES = LANGUAGE_CONFIG.get("stage_names", {})


def language_name(code):
    if code == "hing":
        return "Hinglish"
    normalized = "hi" if code == "hing" else code
    item = next((language for language in LANGUAGE_CONFIG["languages"] if language["code"] == normalized), None)
    return item["name"] if item else "English"


def language_for_text(text):
    return LANGS.get(" ".join(str(text or "").strip().lower().split()))


def language_provider_code(code):
    normalized = "hi" if code == "hing" else code
    item = next((language for language in LANGUAGE_CONFIG["languages"] if language["code"] == normalized), None)
    return item["bhashini_code"] if item else None
STAGE_HI = {"cutting": "कटाई", "stitching": "सिलाई", "finishing": "फिनिशिंग", "packing": "पैकिंग"}
M = {
 "menu": {"en": "Welcome to Sakhi Khata.\nChoose your language:\n1 English\n2 हिन्दी\n3 Hinglish",
          "hi": "सखी खाता में स्वागत है।\nभाषा चुनें:\n1 English\n2 हिन्दी\n3 Hinglish",
          "hing": "Sakhi Khata mein swagat hai.\nBhasha chunein:\n1 English\n2 हिन्दी\n3 Hinglish"},
 "welcome_language": {"en": "Welcome to Sakhi Khata.\nChoose your language:\n1 English\n2 हिन्दी\n3 Hinglish",
                      "hi": "सखी खाता में स्वागत है।\nभाषा चुनें:\n1 English\n2 हिन्दी\n3 Hinglish",
                      "hing": "Sakhi Khata mein swagat hai.\nBhasha chunein:\n1 English\n2 हिन्दी\n3 Hinglish"},
 "ask_name": {"en": "What is your name?", "hi": "आपका नाम क्या है?", "hing": "Aapka naam kya hai?"},
 "ask_role": {"en": "Who are you?\n1 SHG member (I work in the group)\n2 Buyer (I place orders)",
              "hi": "आप कौन हैं?\n1 SHG सदस्य (समूह में काम)\n2 खरीदार (सामान खरीदना)",
              "hing": "Aap kaun hain?\n1 SHG member (group mein kaam)\n2 Buyer (samaan khareedna)"},
 "consent_buyer": {"en": "Your order and delivery details will be shared with the group making them. Is that okay?\n1 I agree\n2 No",
                   "hi": "आपके ऑर्डर और डिलीवरी की जानकारी बनाने वाले समूह के साथ साझा होगी। क्या यह ठीक है?\n1 हाँ\n2 नहीं",
                   "hing": "Aapke order aur delivery ki jaankari banane wale group ke saath share hogi. Kya yeh theek hai?\n1 Haan\n2 Nahi"},
 "consent_member": {"en": "Your group leader can see your work and pay details. Other members cannot. Is that okay?\n1 I agree\n2 No",
                    "hi": "आपके समूह के लीडर आपका काम और भुगतान देख सकते हैं। दूसरे सदस्य नहीं। क्या यह ठीक है?\n1 हाँ\n2 नहीं",
                    "hing": "Aapke group leader aapka kaam aur payment dekh sakte hain. Doosre members nahi. Kya yeh theek hai?\n1 Haan\n2 Nahi"},
 "registered_buyer": {"en": "✅ Welcome, {name}! You are registered as a buyer.\nWhat would you like to do?\n1 Place an order\n2 Check my orders\n3 Talk to the group\n4 Open my dashboard\nSend 9 any time to see this list.",
                       "hi": "✅ स्वागत है, {name}! आपका रजिस्ट्रेशन हो गया है।\nआप क्या करना चाहते हैं?\n1 नया ऑर्डर देना\n2 मेरे ऑर्डर देखना\n3 समूह से बात करना\n4 मेरा डैशबोर्ड खोलना\nयह सूची देखने के लिए कभी भी 9 भेजें।",
                       "hing": "✅ Swagat hai, {name}! Aapka registration ho gaya hai.\nAap kya karna chahte hain?\n1 Naya order dena\n2 Mere orders dekhna\n3 Group se baat karna\n4 Mera dashboard kholna\nYeh list dekhne ke liye kabhi bhi 9 bhejein."},
 "registered_member": {"en": "✅ Your registration is complete, {name}.\nWhat would you like to do?\n1 My tasks\n2 Report work\n3 My pay\n4 Talk to my leader\n5 Open my dashboard\nSend 9 for this list.",
                        "hi": "✅ आपका रजिस्ट्रेशन हो गया है, {name}।\nआप क्या करना चाहते हैं?\n1 मेरे काम\n2 काम की जानकारी दें\n3 मेरा भुगतान\n4 लीडर से बात करें\n5 डैशबोर्ड खोलें\nइस सूची के लिए 9 भेजें।",
                        "hing": "✅ Aapka registration ho gaya hai, {name}.\nAap kya karna chahte hain?\n1 Mere tasks\n2 Kaam batayein\n3 Mera payment\n4 Leader se baat karein\n5 Dashboard kholein\nIs list ke liye 9 bhejein."},
 "buyer_menu": {"en": "What would you like to do?\n1 Place an order\n2 Check my orders\n3 Talk to the group\n4 Open my dashboard\nSend 9 for this list.",
                "hi": "आप क्या करना चाहते हैं?\n1 नया ऑर्डर देना\n2 मेरे ऑर्डर देखना\n3 समूह से बात करना\n4 डैशबोर्ड खोलना\nइस सूची के लिए 9 भेजें।",
                "hing": "Aap kya karna chahte hain?\n1 Naya order dena\n2 Mere orders dekhna\n3 Group se baat karna\n4 Dashboard kholna\nIs list ke liye 9 bhejein."},
 "member_menu": {"en": "What would you like to do?\n1 My tasks\n2 Report work\n3 My pay\n4 Talk to my leader\n5 Open my dashboard\nSend 9 for this list.",
                 "hi": "आप क्या करना चाहते हैं?\n1 मेरे काम\n2 काम की जानकारी दें\n3 मेरा भुगतान\n4 लीडर से बात करें\n5 डैशबोर्ड खोलें\nइस सूची के लिए 9 भेजें।",
                 "hing": "Aap kya karna chahte hain?\n1 Mere tasks\n2 Kaam batayein\n3 Mera payment\n4 Leader se baat karein\n5 Dashboard kholein\nIs list ke liye 9 bhejein."},
 "leader_menu": {"en": "What would you like to do?\n1 New orders ({new})\n2 Orders in progress ({active})\n3 Samples to check ({samples})\n4 Payments to approve ({payments})\n5 More\nSend 9 for this list.",
                 "hi": "आप क्या करना चाहते हैं?\n1 नए ऑर्डर ({new})\n2 चल रहे ऑर्डर ({active})\n3 जाँचने के सैंपल ({samples})\n4 मंज़ूर करने के भुगतान ({payments})\n5 और विकल्प\nइस सूची के लिए 9 भेजें।",
                 "hing": "Aap kya karna chahte hain?\n1 Naye orders ({new})\n2 Jaari orders ({active})\n3 Jaanchne ke samples ({samples})\n4 Manzoori ke payments ({payments})\n5 Aur options\nIs list ke liye 9 bhejein."},
 "leader_more": {"en": "More options:\n1 Open my dashboard\n2 Review all orders\n9 Main menu",
                 "hi": "और विकल्प:\n1 मेरा डैशबोर्ड खोलें\n2 सभी ऑर्डर देखें\n9 मुख्य मेनू",
                 "hing": "Aur options:\n1 Mera dashboard kholein\n2 Sabhi orders dekhein\n9 Main menu"},
 "invalid_choice": {"en": "Please reply with one of the numbers shown.",
                    "hi": "दिए गए नंबरों में से एक भेजें।",
                    "hing": "Dikhaye gaye numbers mein se ek bhejein."},
 "session_expired": {"en": "Welcome back. Your saved step expired. Let's start again.",
                     "hi": "वापस स्वागत है। पिछला चरण समाप्त हो गया। चलिए फिर से शुरू करें।",
                     "hing": "Wapas swagat hai. Pichhla step khatam ho gaya. Chaliye phir shuru karein."},
 "cancelled": {"en": "Okay, stopped. Send 9 for the menu.",
               "hi": "ठीक है, रोक दिया। मेनू के लिए 9 भेजें।",
               "hing": "Theek hai, rok diya. Menu ke liye 9 bhejein."},
 "declined_consent": {"en": "No problem. We did not register you. You can message us again any time.",
                      "hi": "कोई बात नहीं। आपका रजिस्ट्रेशन नहीं हुआ। आप कभी भी फिर संदेश भेज सकते हैं।",
                      "hing": "Koi baat nahi. Aapka registration nahi hua. Aap kabhi bhi phir message bhej sakte hain."},
 "unregistered": {"en": "This number is not registered. Please ask your group leader to add you.",
                  "hi": "यह नंबर रजिस्टर नहीं है। अपने समूह के लीडर से जोड़ने के लिए कहें।",
                  "hing": "Yeh number register nahi hai. Apne group leader se judne ke liye kahein."},
 "group_code_invalid": {"en": "That group code did not work. Check it with your leader and try again.",
                        "hi": "यह समूह कोड काम नहीं किया। लीडर से पूछकर फिर कोशिश करें।",
                        "hing": "Yeh group code kaam nahi kiya. Leader se poochkar phir koshish karein."},
 "order_placed": {"en": "✅ Order #{order} sent to {group}. You will get a price quote here soon.\nSend 9 for the menu.",
                  "hi": "✅ ऑर्डर #{order} {group} को भेजा गया। जल्द कीमत का जवाब यहाँ मिलेगा।\nमेनू के लिए 9 भेजें।",
                  "hing": "✅ Order #{order} {group} ko bheja gaya. Jaldi price quote yahin milega.\nMenu ke liye 9 bhejein."},
 "new_order_notice": {"en": "New order #{order} from {buyer}: {qty} {product}, ₹{price} each, due in {days} days.\n1 Open this order\n2 Later",
                      "hi": "{buyer} का नया ऑर्डर #{order}: {qty} {product}, ₹{price} प्रति पीस, {days} दिन में चाहिए।\n1 यह ऑर्डर खोलें\n2 बाद में",
                      "hing": "{buyer} ka naya order #{order}: {qty} {product}, ₹{price} har piece, {days} din mein chahiye.\n1 Yeh order kholein\n2 Baad mein"},
 "accepted_order_action": {"en": "The buyer accepted the quote for order #{order} (₹{price} per piece).\n1 Open the order\n2 Later",
                           "hi": "ऑर्डर #{order} की कीमत खरीदार ने मंज़ूर की (₹{price} प्रति पीस)।\n1 ऑर्डर खोलें\n2 बाद में",
                           "hing": "Order #{order} ka quote buyer ne manzoor kiya (₹{price} har piece).\n1 Order kholein\n2 Baad mein"},
 "talk_requested": {"en": "I told your group leader. They will contact you on this number.",
                    "hi": "मैंने आपके समूह के लीडर को बता दिया। वे इसी नंबर पर आपसे बात करेंगे।",
                    "hing": "Maine aapke group leader ko bata diya. Woh isi number par baat karenge."},
 "talk_unavailable": {"en": "I could not reach a group leader. Ask your coordinator for help. Send 9 for the menu.",
                      "hi": "समूह के लीडर से संपर्क नहीं हो पाया। सहायता के लिए समन्वयक से कहें। मेनू के लिए 9 भेजें।",
                      "hing": "Group leader se sampark nahi ho paya. Madad ke liye coordinator se kahein. Menu ke liye 9 bhejein."},
 "dashboard_link": {"en": "Open your dashboard with this secure link:",
                    "hi": "इस सुरक्षित लिंक से अपना डैशबोर्ड खोलें:",
                    "hing": "Is surakshit link se apna dashboard kholein:"},
 "dashboard_unavailable": {"en": "A dashboard link is not available right now. Send 9 for the menu.",
                           "hi": "अभी डैशबोर्ड लिंक उपलब्ध नहीं है। मेनू के लिए 9 भेजें।",
                           "hing": "Abhi dashboard link nahi mila. Menu ke liye 9 bhejein."},
 "already_registered": {"en": "This number is already registered. Send 9 for the menu.",
                        "hi": "यह नंबर पहले से रजिस्टर है। मेनू के लिए 9 भेजें।",
                        "hing": "Yeh number pehle se register hai. Menu ke liye 9 bhejein."},
 "join_approved": {"en": "✅ Your leader approved you. Welcome to the group!\n1 My tasks\n2 Report work\n3 My pay\n4 Talk to my leader\n5 Open my dashboard\nSend 9 for this list.",
                   "hi": "✅ आपके लीडर ने आपको समूह में मंज़ूरी दी। स्वागत है!\n1 मेरे काम\n2 काम की जानकारी दें\n3 मेरा भुगतान\n4 लीडर से बात करें\n5 डैशबोर्ड खोलें\nइस सूची के लिए 9 भेजें।",
                   "hing": "✅ Aapke leader ne aapko group mein manzoori di. Swagat hai!\n1 Mere tasks\n2 Kaam batayein\n3 Mera payment\n4 Leader se baat karein\n5 Dashboard kholein\nIs list ke liye 9 bhejein."},
 "ask_skill": {"en": "Your skill?\n1 cutting\n2 stitching\n3 finishing\n4 packing",
               "hi": "आपका हुनर?\n1 कटाई\n2 सिलाई\n3 फिनिशिंग\n4 पैकिंग",
               "hing": "Aapka hunar?\n1 cutting\n2 stitching\n3 finishing\n4 packing"},
 "ask_group_code": {"en": "Enter the group code your leader gave you.\nReply 0 to go back or 9 for the menu.",
                    "hi": "अपने लीडर से मिला समूह कोड लिखें।\nपीछे जाने के लिए 0 या मेनू के लिए 9 भेजें।",
                    "hing": "Leader se mila group code bhejein.\nPeechhe jaane ke liye 0 ya menu ke liye 9 bhejein."},
 "join_waiting": {"en": "Your request is waiting for your group leader. I will message you when it is reviewed.",
                  "hi": "आपका अनुरोध समूह के लीडर के पास है। उनके जवाब पर आपको संदेश मिलेगा।",
                  "hing": "Aapki request group leader ke paas hai. Jawab aate hi message milega."},
 "leader_join_request": {"en": "{name} wants to join. Skill: {skill}\n1 Approve\n2 Reject",
                         "hi": "{name} समूह में जुड़ना चाहते हैं। काम: {skill}\n1 मंज़ूर करें\n2 मना करें",
                         "hing": "{name} group mein judna chahte hain. Kaam: {skill}\n1 Manzoor karein\n2 Mana karein"},
 "join_rejected": {"en": "Your group membership request was not approved. Please speak with your group leader.",
                   "hi": "आपकी समूह सदस्यता का अनुरोध मंज़ूर नहीं हुआ। कृपया अपने लीडर से बात करें।",
                   "hing": "Aapki group membership request approve nahi hui. Apne leader se baat karein."},
 "lang_set": {"en": "Language set to English. Send 9 for the menu.",
              "hi": "भाषा हिन्दी कर दी गई। मेनू के लिए 9 भेजें।",
              "hing": "Bhasha Hinglish kar di gayi. Menu ke liye 9 bhejein."},
 "join_request_approved": {"en": "Join request #{order} approved. Send 9 for the menu.",
                           "hi": "समूह में जुड़ने का अनुरोध #{order} मंज़ूर हुआ। मेनू के लिए 9 भेजें।",
                           "hing": "Join request #{order} manzoor hui. Menu ke liye 9 bhejein."},
 "join_request_rejected": {"en": "Join request #{order} declined. Send 9 for the menu.",
                           "hi": "समूह में जुड़ने का अनुरोध #{order} मना किया गया। मेनू के लिए 9 भेजें।",
                           "hing": "Join request #{order} mana hui. Menu ke liye 9 bhejein."},
 "try_again": {"en": "Something went wrong on our side. Please try again in a minute. Send 9 for the menu.",
               "hi": "हमारी ओर से कुछ गड़बड़ हुई। एक मिनट बाद फिर कोशिश करें। मेनू के लिए 9 भेजें।",
               "hing": "Hamari taraf se kuch gadbad hui. Ek minute baad phir koshish karein. Menu ke liye 9 bhejein."},
 "owner_role_changed": {"en": "You are now: {role}.\nSend 9 for the menu.",
                        "hi": "अब आप {role} का दृश्य देख रहे हैं।\nमेनू के लिए 9 भेजें।",
                        "hing": "Ab aap {role} ka view dekh rahe hain.\nMenu ke liye 9 bhejein."},
 "task": {"en": "Order #{o}: your task is {stage} x{n} (Rs {pay}). Reply ACCEPT {o} to confirm, or DECLINE {o} if you cannot.",
          "hi": "ऑर्डर #{o}: आपका काम {stage} x{n} (Rs {pay}) है। पक्का करने के लिए ACCEPT {o}, न कर सकें तो DECLINE {o} भेजें।",
          "hing": "Order #{o}: aapka kaam {stage} x{n} (Rs {pay}) hai. Pakka karne ke liye ACCEPT {o}, na kar saken to DECLINE {o} bhejein."},
 "task_line": {"en": "Order #{o}: {stage} x{n} = Rs {pay}, done {done}/{n} [{st}]",
               "hi": "ऑर्डर #{o}: {stage} x{n} = Rs {pay}, पूरा {done}/{n} [{st}]",
               "hing": "Order #{o}: {stage} x{n} = Rs {pay}, done {done}/{n} [{st}]"},
 "no_tasks": {"en": "No tasks.", "hi": "अभी कोई काम नहीं।", "hing": "Abhi koi kaam nahi."},
 "no_earn": {"en": "No earnings yet.", "hi": "अभी कोई कमाई दर्ज नहीं।", "hing": "Abhi koi kamai darj nahi."},
 "pay_ready": {"en": "Order #{o}: your pay is ready to review. Send EARNINGS, then APPROVE {o} or DISPUTE {o} <reason>.",
               "hi": "ऑर्डर #{o}: आपका भुगतान देखने के लिए तैयार है। EARNINGS भेजें, फिर APPROVE {o} या DISPUTE {o} <कारण>।",
               "hing": "Order #{o}: aapka payment dekhne ke liye ready hai. EARNINGS bhejein, phir APPROVE {o} ya DISPUTE {o} <karan>."},
 "task_due": {"en": "Reminder, order #{o}: {left} {stage} pieces still to do. Delivery is in {d} day(s). Open My tasks to report progress, or send 9 for the menu.",
              "hi": "याद दिलाना, ऑर्डर #{o}: {stage} के {left} पीस बाकी हैं। डिलीवरी में {d} दिन। काम की जानकारी देने के लिए मेरे काम खोलें या मेनू के लिए 9 भेजें।",
              "hing": "Yaad dilana, order #{o}: {stage} ke {left} pieces baaki hain. Delivery mein {d} din. Kaam batane ke liye Mere tasks kholein ya menu ke liye 9 bhejein."},
 "task_due_now": {"en": "Order #{o}: {left} {stage} pieces are still to do and delivery is due today or overdue. Open My tasks to report progress or tell your leader if you need help.",
                  "hi": "ऑर्डर #{o}: {stage} के {left} पीस बाकी हैं और डिलीवरी आज है या देर हो चुकी है। काम की जानकारी दें या मदद के लिए लीडर को बताएँ।",
                  "hing": "Order #{o}: {stage} ke {left} pieces baaki hain aur delivery aaj hai ya late. My tasks kholkar kaam batayein ya madad ke liye leader ko kahein."},
 "pay_nudge": {"en": "Order #{o}: your pay is still waiting for review. Open My pay from your menu to review it.",
               "hi": "ऑर्डर #{o}: आपका भुगतान अभी जाँच का इंतज़ार कर रहा है। मेनू से मेरा भुगतान खोलें।",
               "hing": "Order #{o}: aapka payment abhi jaanch ka intezaar kar raha hai. Menu se Mera payment kholein."},
 "task_accepted": {"en": "Thank you! You accepted your task in order #{o}. The leader has been told.", "hi": "धन्यवाद! आपने ऑर्डर #{o} का काम मंज़ूर कर लिया। लीडर को बता दिया गया है।", "hing": "Dhanyavaad! Aapne order #{o} ka kaam accept kar liya. Leader ko bata diya gaya hai."},
 "declined": {"en": "Your task is released. No penalty. The leader will replan.", "hi": "आपका काम छोड़ दिया गया। कोई जुर्माना नहीं। लीडर नई योजना बनाएँगी।", "hing": "Aapka kaam chhod diya gaya. Koi penalty nahi. Leader naya plan banayengi."},
 "disputed": {"en": "Your dispute is recorded. The payment waits until it is resolved.", "hi": "आपकी शिकायत दर्ज हो गई। समाधान तक भुगतान रुका रहेगा।", "hing": "Aapki shikayat darj ho gayi. Resolve hone tak payment ruka rahega."},
 "thanks": {"en": "Thank you. Order status: {st}.", "hi": "धन्यवाद। ऑर्डर की स्थिति: {st}.", "hing": "Dhanyavaad. Order status: {st}."},
 "done_ok": {"en": "Recorded: {n} of {tot} {stage} pieces done for order #{o}.", "hi": "दर्ज: ऑर्डर #{o} में {stage} के {n}/{tot} पीस पूरे।", "hing": "Darj: order #{o} mein {stage} ke {n}/{tot} pieces poore."},
 "sample_ok": {"en": "Sample for order #{o} sent to the leader{photo}. She will review it before you make more.", "hi": "ऑर्डर #{o} का सैंपल लीडर को भेज दिया{photo}। और बनाने से पहले वे जाँच करेंगी।", "hing": "Order #{o} ka sample leader ko bhej diya{photo}. Zyada banane se pehle woh check karengi."},
 "measuring_card_tip": {"en": "For the size check, print this card, place it beside the piece, and take a photo from above: {url}",
                        "hi": "नाप जाँचने के लिए यह कार्ड प्रिंट करें, पीस के पास रखें और ऊपर से फोटो लें: {url}",
                        "hing": "Size check ke liye yeh card print karein, piece ke paas rakhein aur upar se photo lein: {url}"},
 "q_pass": {"en": "Order #{o}: your first sample passed. Carry on.", "hi": "ऑर्डर #{o}: आपका पहला सैंपल पास हो गया। आगे बढ़ें।", "hing": "Order #{o}: aapka pehla sample pass ho gaya. Aage badhein."},
 "q_rework": {"en": "Order #{o}: {n} piece(s) need rework. Reason: {why}. Nothing is deducted: rework pieces are paid once they pass.", "hi": "ऑर्डर #{o}: {n} पीस दोबारा ठीक करने हैं। कारण: {why}। कोई कटौती नहीं: ठीक होने पर पूरा भुगतान।", "hing": "Order #{o}: {n} piece(s) dobara theek karne hain. Karan: {why}. Koi katauti nahi: theek hone par poora payment."},
 "q_retake": {"en": "Order #{o}: please send the sample photo again. Next, open My tasks and send a new photo.",
              "hi": "ऑर्डर #{o}: कृपया सैंपल की फोटो फिर भेजें। अगला कदम: मेरे काम में नई फोटो भेजें।",
              "hing": "Order #{o}: sample photo phir bhejein. Agla kadam: Mere kaam mein nayi photo bhejein."},
 "quote_action": {"en": "Quote for order #{order}: ₹{price} each, ₹{total} total. Accept this quote?\n1 Yes\n2 Talk to the group\n3 Cancel the order",
                  "hi": "ऑर्डर #{order} की कीमत: ₹{price} प्रति पीस, कुल ₹{total}। क्या आप यह कीमत मंज़ूर करते हैं?\n1 हाँ\n2 समूह से बात करें\n3 ऑर्डर रद्द करें",
                  "hing": "Order #{order} ki price: ₹{price} har piece, kul ₹{total}. Kya aap yeh price manzoor karte hain?\n1 Haan\n2 Group se baat karein\n3 Order radd karein"},
 "task_action": {"en": "Task for order #{order}: {stage}, {units} pieces, expected pay ₹{pay}. Due {date}.\n1 Accept\n2 I cannot do it",
                 "hi": "ऑर्डर #{order} का काम: {stage}, {units} पीस, अपेक्षित भुगतान ₹{pay}। तारीख: {date}।\n1 मंज़ूर करें\n2 मैं नहीं कर सकती",
                 "hing": "Order #{order} ka kaam: {stage}, {units} pieces, expected payment ₹{pay}. Tareekh: {date}.\n1 Manzoor karein\n2 Main nahi kar sakti"},
 "task_started": {"en": "Task for order #{order} is ready: {stage}, {units} pieces. Due {date}.\n1 Report work\n2 My tasks\n9 Menu",
                   "hi": "ऑर्डर #{order} का काम तैयार है: {stage}, {units} पीस। तारीख: {date}।\n1 काम बताएँ\n2 मेरे काम\n9 मेनू",
                   "hing": "Order #{order} ka kaam taiyar hai: {stage}, {units} pieces. Tareekh: {date}.\n1 Kaam batayein\n2 Mere tasks\n9 Menu"},
 "payout_action": {"en": "Expected pay for order #{order}: ₹{amount} for {units} piece(s), including {pending} pieces still awaiting rework. Is this correct?\n1 Yes, approve\n2 Something is wrong",
                   "hi": "ऑर्डर #{order} का अपेक्षित भुगतान: {units} पीस के लिए ₹{amount}, जिसमें {pending} पीस दोबारा काम के इंतज़ार में हैं। क्या यह सही है?\n1 हाँ, मंज़ूर करें\n2 कुछ गलत है",
                   "hing": "Order #{order} ka expected payment: {units} pieces ke liye ₹{amount}, jismein {pending} pieces dobara kaam ke intezaar mein hain. Kya yeh sahi hai?\n1 Haan, manzoor karein\n2 Kuch galat hai"},
 "leader_payout_action": {"en": "Order #{order}: approve the payout of ₹{amount} for {units} pieces?\n1 Yes, approve\n2 Later",
                          "hi": "ऑर्डर #{order}: {units} पीस के लिए ₹{amount} का भुगतान मंज़ूर करें?\n1 हाँ, मंज़ूर करें\n2 बाद में",
                          "hing": "Order #{order}: {units} pieces ke liye ₹{amount} ka payment manzoor karein?\n1 Haan, manzoor karein\n2 Baad mein"},
 "delivery_action": {"en": "Order #{order}: {units} pieces were dispatched via {courier}{tracking}. To confirm delivery, how many arrived?\n1 Enter the number received\n2 Later",
                     "hi": "ऑर्डर #{order}: {units} पीस {courier}{tracking} से भेजे गए। डिलीवरी की पुष्टि के लिए कितने पीस मिले?\n1 मिली संख्या लिखें\n2 बाद में",
                     "hing": "Order #{order}: {units} pieces {courier}{tracking} se bheje gaye. Delivery confirm karne ke liye kitne pieces mile?\n1 Mili hui sankhya bhejein\n2 Baad mein"},
 "leader_risk_action": {"en": "Order #{order}: the current pace may leave {shortfall} pieces unfinished, with {days} day(s) to delivery.\n1 Open the order\n2 Later",
                        "hi": "ऑर्डर #{order}: मौजूदा रफ़्तार से {shortfall} पीस अधूरे रह सकते हैं; डिलीवरी में {days} दिन हैं।\n1 ऑर्डर खोलें\n2 बाद में",
                        "hing": "Order #{order}: abhi ki raftaar se {shortfall} pieces adhure reh sakte hain; delivery mein {days} din hain.\n1 Order kholein\n2 Baad mein"},
 "leader_sample_action": {"en": "Order #{order}: {count} sample(s) are waiting for review. Members cannot continue until you decide.\n1 Review this order\n2 Later",
                          "hi": "ऑर्डर #{order}: {count} सैंपल जाँच के इंतज़ार में हैं। आपके निर्णय तक सदस्य आगे काम नहीं कर सकते।\n1 ऑर्डर जाँचें\n2 बाद में",
                          "hing": "Order #{order}: {count} samples jaanch ka intezaar kar rahe hain. Aapke faisle tak members aage kaam nahi kar sakte.\n1 Order jaanchein\n2 Baad mein"},
 "multiple_actions": {"en": "Several items need your attention. Reply with the item number:\n{items}",
                      "hi": "कुछ कामों पर आपका ध्यान चाहिए। किसी काम का नंबर भेजें:\n{items}",
                      "hing": "Kuch kaamon par aapka dhyan chahiye. Kisi kaam ka number bhejein:\n{items}"},
 "action_cancelled": {"en": "Okay, left for later. Send 9 for your menu.",
                      "hi": "ठीक है, इसे बाद के लिए छोड़ दिया। मेनू के लिए 9 भेजें।",
                      "hing": "Theek hai, baad ke liye chhod diya. Menu ke liye 9 bhejein."},
 "ask_pay_problem": {"en": "Please describe what is wrong with the pay for order #{order}.",
                     "hi": "कृपया बताएं कि ऑर्डर #{order} के भुगतान में क्या गलत है।",
                     "hing": "Order #{order} ke payment mein kya galat hai, batayein."},
 "ask_received": {"en": "How many pieces did you receive for order #{order}?",
                  "hi": "ऑर्डर #{order} में आपको कितने पीस मिले?",
                  "hing": "Order #{order} mein aapko kitne pieces mile?"},
 "action_done": {"en": "✅ Recorded.",
                 "hi": "✅ दर्ज कर लिया।",
                 "hing": "✅ Darj kar liya."},
 "quote_accepted": {"en": "✅ Quote accepted. The group can start work.",
                    "hi": "✅ कीमत मंज़ूर। समूह काम शुरू कर सकता है।",
                    "hing": "✅ Price manzoor. Group kaam shuru kar sakta hai."},
 "quote_confirm": {"en": "Send the quote for order #{order} at ₹{price} per piece (₹{total} total)?\n1 Yes, send it\n2 No",
                   "hi": "ऑर्डर #{order} के लिए ₹{price} प्रति पीस (कुल ₹{total}) की कीमत भेजें?\n1 हाँ, भेजें\n2 नहीं",
                   "hing": "Order #{order} ke liye ₹{price} har piece (kul ₹{total}) ka quote bhejein?\n1 Haan, bhejein\n2 Nahi"},
 "start_confirm": {"en": "Start production for order #{order} with {members} assigned member(s)?\n1 Yes, start\n2 No",
                   "hi": "ऑर्डर #{order} के {members} सदस्यों के साथ उत्पादन शुरू करें?\n1 हाँ, शुरू करें\n2 नहीं",
                   "hing": "Order #{order} ke {members} members ke saath production shuru karein?\n1 Haan, shuru karein\n2 Nahi"},
 "payout_confirm": {"en": "Propose pay for order #{order}:\n{lines}\nTotal expected: ₹{total}.\n1 Yes, send for approval\n2 No",
                    "hi": "ऑर्डर #{order} के भुगतान का प्रस्ताव:\n{lines}\nकुल अपेक्षित: ₹{total}।\n1 हाँ, मंज़ूरी के लिए भेजें\n2 नहीं",
                    "hing": "Order #{order} ke payment ka proposal:\n{lines}\nKul expected: ₹{total}.\n1 Haan, manzoori ke liye bhejein\n2 Nahi"},
 "leader_payout_confirm": {"en": "Approve the payout for order #{order}: ₹{amount} for {units} pieces?\n1 Yes, approve\n2 No",
                           "hi": "ऑर्डर #{order} का भुगतान मंज़ूर करें: {units} पीस के लिए ₹{amount}?\n1 हाँ, मंज़ूर करें\n2 नहीं",
                           "hing": "Order #{order} ka payment manzoor karein: {units} pieces ke liye ₹{amount}?\n1 Haan, manzoor karein\n2 Nahi"},
 "order_cancelled": {"en": "Order #{order} was cancelled.",
                     "hi": "ऑर्डर #{order} रद्द कर दिया गया।",
                     "hing": "Order #{order} radd kar diya gaya."},
 "delivery_received": {"en": "Thank you. Order #{order}: {received} of {ordered} pieces received. Status: {status}.",
                       "hi": "धन्यवाद। ऑर्डर #{order}: {ordered} में से {received} पीस मिले। स्थिति: {status}।",
                       "hing": "Dhanyavaad. Order #{order}: {ordered} mein se {received} pieces mile. Status: {status}."},
 "action_title_quote": {"en": "Order #{order}: quote needs your answer",
                        "hi": "ऑर्डर #{order}: कीमत पर जवाब दें",
                        "hing": "Order #{order}: price par jawab dein"},
 "action_title_task": {"en": "Order #{order}: task needs your answer",
                       "hi": "ऑर्डर #{order}: काम पर जवाब दें",
                       "hing": "Order #{order}: kaam par jawab dein"},
 "action_title_payout": {"en": "Order #{order}: pay needs your review",
                         "hi": "ऑर्डर #{order}: भुगतान जाँचें",
                         "hing": "Order #{order}: payment jaanchein"},
 "action_title_leader_payout": {"en": "Order #{order}: payout approval needed",
                                "hi": "ऑर्डर #{order}: भुगतान मंज़ूर करें",
                                "hing": "Order #{order}: payment manzoor karein"},
 "action_title_join": {"en": "Join request #{order}: review needed",
                       "hi": "जुड़ने का अनुरोध #{order}: जाँचें",
                       "hing": "Join request #{order}: jaanchein"},
 "action_title_order": {"en": "Order #{order}: review needed",
                        "hi": "ऑर्डर #{order}: जाँचें",
                        "hing": "Order #{order}: jaanchein"},
 "action_title_plan": {"en": "Order #{order}: make the work plan",
                       "hi": "ऑर्डर #{order}: काम की योजना बनाएँ",
                       "hing": "Order #{order}: kaam ki yojana banayein"},
 "action_title_delivery": {"en": "Order #{order}: confirm delivery",
                           "hi": "ऑर्डर #{order}: डिलीवरी की पुष्टि करें",
                           "hing": "Order #{order}: delivery confirm karein"},
 "action_title_risk": {"en": "Order #{order}: {shortfall} pieces short in {days} day(s)",
                       "hi": "ऑर्डर #{order}: {days} दिन में {shortfall} पीस कम हो सकते हैं",
                       "hing": "Order #{order}: {days} din mein {shortfall} pieces kam ho sakte hain"},
 "action_title_sample": {"en": "Order #{order}: {count} sample(s) to review",
                          "hi": "ऑर्डर #{order}: {count} सैंपल जाँचें",
                          "hing": "Order #{order}: {count} samples jaanchein"},
}
PAY_TEMPLATES = LANGUAGE_CONFIG.get("pay_templates", {})
M.update({
    key: {**translations, "hing": translations.get("hi", translations["en"])}
    for key, translations in PAY_TEMPLATES.items()
})
STATUS = {
    "submitted": ("Waiting for quote", "कीमत का इंतज़ार", "Quote ka intezaar"),
    "quoted": ("Quote ready", "कीमत तैयार", "Quote taiyar"),
    "accepted": ("Confirmed", "पुष्टि हुई", "Pushti hui"),
    "planned": ("Being planned", "योजना बन रही है", "Yojana ban rahi hai"),
    "in_production": ("Work in progress", "काम जारी है", "Kaam jaari hai"),
    "ready_for_delivery": ("Ready for delivery", "डिलीवरी के लिए तैयार", "Delivery ke liye taiyar"),
    "dispatched": ("On the way", "रास्ते में", "Raaste mein"),
    "partially_delivered": ("Partly delivered", "कुछ सामान मिला", "Kuch samaan mila"),
    "closed": ("Delivered", "डिलीवर हो गया", "Deliver ho gaya"),
    "settled": ("Completed", "पूरा हुआ", "Poora hua"),
    "payout_pending": ("Awaiting payment approval", "भुगतान की मंज़ूरी बाकी", "Payment ki manzoori baaki"),
    "blocked": ("On hold", "रुका हुआ", "Ruka hua"),
    "cancelled": ("Cancelled", "रद्द", "Radd"),
    "pending": ("Waiting for review", "जाँच का इंतज़ार", "Jaanch ka intezaar"),
    "passed": ("Passed", "पास", "Pass"),
    "rework": ("Needs rework", "दोबारा काम चाहिए", "Dobara kaam chahiye"),
}
def t(key, lang, **kw):
    config_messages = LANGUAGE_CONFIG.get("messages", {})
    if key in config_messages:
        language = "hi" if lang == "hing" and "hi" in config_messages[key] else lang
        template = config_messages[key].get(language or "en") or config_messages[key]["en"]
    else:
        d = M[key]
        if lang == "hing" and key in LANGUAGE_CONFIG.get("pay_templates", {}):
            lang = "hi"
        template = d.get(lang or "en", d["en"])
    return template.format(**kw)

def legacy_t(key, lang, **kw):
    translations = M[key]
    template = translations.get(lang or "en", translations["en"])
    return template.format(**kw)

def stage(s, lang):
    normalized = "hi" if lang == "hing" else lang
    return STAGE_NAMES.get(normalized, {}).get(s, STAGE_HI.get(s, s))
def action_text(item, lang):
    args = dict(item.get("args", {}))
    if "stage_code" in args:
        args["stage"] = stage(args.pop("stage_code"), lang)
    if item.get("key") == "leader_join_request":
        args["skill"] = stage(args.get("skill"), lang) or "not specified"
    return t(item["key"], lang, **args)
def status_label(value, lang="en"):
    labels = STATUS.get(value)
    if not labels:
        return str(value or "").replace("_", " ")
    return labels[{"en": 0, "hi": 1, "hing": 2}.get(lang or "en", 0)]
def explain(l, lang):
    """Pay slip in the member's language. Numbers come from the engine; this only phrases them."""
    if lang not in ("hi", "hing"):
        import engine as E; return E.explain(l)
    try:
        accepted = int(l.get("accepted") or 0)
        pending = int(l.get("pending") or 0)
    except (TypeError, ValueError):
        accepted, pending = 0, 0
    made, st = accepted + pending, stage(str(l.get("stage") or "work"), lang)
    if lang == "hi":
        s = f"{l.get('name', 'सदस्य')}, आपने {made} {st} पीस बनाए। {accepted} पास हुए, Rs {l.get('rate', 0)} प्रति पीस = Rs {l.get('paid', 0)}।"
        if pending: s += f" {pending} पीस दोबारा ठीक करने हैं; पास होने पर Rs {l.get('pending_amount', 0)} जुड़ेंगे।"
        return s + f" कुल अपेक्षित: Rs {l.get('total_expected', 0)}। किसी भी एंट्री पर सवाल हो तो DISPUTE भेजें।"
    s = f"{l.get('name', 'Member')}, aapne {made} {st} pieces banaye. {accepted} pass hue, Rs {l.get('rate', 0)} per piece = Rs {l.get('paid', 0)}."
    if pending: s += f" {pending} pieces rework ke liye hain; pass hone par Rs {l.get('pending_amount', 0)} judenge."
    return s + f" Total expected: Rs {l.get('total_expected', 0)}. Kisi bhi entry par sawaal ho to DISPUTE bhejein."
