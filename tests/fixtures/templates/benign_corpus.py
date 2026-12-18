"""Synthetic BENIGN corpus for the false-positive review of case-template keyword packs (tests/test_templates_fp.py).

Everyday Indian messages, bank / UPI notifications, office e-mail, IT chatter, shopping, health, cricket, school and
family chat - in English, romanised Hindi (Hinglish) and Hindi, with some Bengali / Tamil / Marathi lines. It
deliberately contains "hard negatives": benign uses of words that also appear in crime slang (a shop's 'maal aa
gaya', bank 'never share your OTP' warnings, prescriptions, 'admin panel', 'kill the process', printer cartridges,
wedding 'lifafa', the district name Doda, the first name Kush ...). Entirely invented (CC0); no real people.

docs() -> [(doc_id, text)] - deterministic: same output on every run.
"""
from __future__ import annotations

import random

BANK = [
    "Your OTP for transaction of Rs 1,250.00 at ONLINE STORE is 482913. Do not share it with anyone. -XYZ Bank",
    "Dear Customer, never share your OTP, PIN or CVV with anyone. Bank never asks for these details.",
    "482913 is your OTP to login to XYZ Bank NetBanking. Valid for 5 minutes. Do not share this OTP.",
    "Rs 500.00 debited from A/c XX1234 on 12-03-24 to VPA grocer@okbank UPI Ref No 412345678901. Not you? Call 1800 000 000",
    "Rs 15,000 credited to your account XX5678 via NEFT from EMPLOYER PVT LTD. Avl bal Rs 42,310.55",
    "Your KYC documents are due for periodic update. Please visit your home branch with ID proof.",
    "Update your KYC at the nearest branch or through the official app to continue uninterrupted services.",
    "Your loan EMI of Rs 12,500 for loan a/c XX9021 is due on 05-04-2024. Please maintain sufficient balance.",
    "Congratulations! Your personal loan is pre-approved. Processing fee 1% applicable. T&C apply.",
    "Mutual fund investments are subject to market risks. Past performance does not indicate guaranteed returns.",
    "Cashback of Rs 50 has been credited to your wallet for the electricity bill payment.",
    "Refund of Rs 799 for order 4021 has been initiated and will reflect in 5-7 working days.",
    "IMPS transfer of Rs 2,000 to beneficiary RAMESH successful. UTR 412398765432.",
    "Your account kit and debit card have been dispatched to your registered address.",
    "Welcome kit with cheque book and ATM card kit delivered. Activate net banking kit using the PIN mailer.",
    "Cash withdrawal of Rs 10,000 at ATM. A withdrawal fee of Rs 21 applies after 5 free transactions.",
    "Your fixed deposit of Rs 1,00,000 has matured. Interest credited.",
    "Dear customer, your credit card statement is ready. Minimum amount due Rs 2,340.",
    "Video KYC: please keep your PAN card ready for the verification call with our agent.",
    "Duplicate SIM issued for your number at the store as requested. Old SIM is now inactive.",
    "eSIM activation successful. Your new eSIM is ready to use.",
    "Your recovery email was changed. If this wasn't you, secure your account.",
    "Electricity bill of Rs 1,430 is due on 10th. Pay on time to avoid late fee.",
    "Lucky draw winners announced at the mall: check the notice board near the food court.",
]

FAMILY_HINGLISH = [
    "kal shaam ko ghar aa jao, mummy ne kheer banayi hai",
    "bhai dukaan ka maal aa gaya hai, kal se sale shuru",
    "maal ready hai, godown se truck kal subah niklega",
    "maal kitna bacha hai stock mein? diwali ke liye order dena hai",
    "maal pahunch gaya, bill whatsapp kar diya hai",
    "kisi ko mat batana, papa ke liye surprise party hai",
    "mummy ko mat batana ki maine phone toda, kal theek karwa dunga",
    "alarm 6 baje ka set kar do please",
    "notes copy kar lo, kal test hai",
    "chai pani ho jaye? office ke neeche milte hain",
    "shaadi mein lifafa kitna dena hai? 1100 theek hai?",
    "cheque bank mein deposit karo aaj hi",
    "rent deposit karo landlord ko, 5 tareekh ho gayi",
    "jaali wala darwaza lagwana hai machhar bahut hain",
    "college id le lo, bina id ke entry nahi hogi",
    "aadhaar ki photocopy aur passport photo le aana",
    "Kush aur Luv dono kal school nahi jayenge, bukhaar hai",
    "Doda se chacha ji aa rahe hain, station lene jaana hai",
    "posto bata recipe: aloo posto bana rahi hoon aaj",
    "kahan ho? phone off kyu hai? call me back",
    "beta ghar aa jao, khana thanda ho raha hai",
    "IPL final kab hai? sab saath dekhenge",
    "kya chakka mara! match dekha? toss jeet ke batting li",
    "bhai teen patti khelte hain diwali pe, sirf masti ke liye",
    "rummy aur ludo khelte the bachpan mein",
    "party kab hai? birthday pe cake main launga",
    "stuff le aana: doodh, bread, ande",
    "delivery boy aa gaya, packet le lo",
    "bhai ye phone second hand mil raha hai, accha hai kya?",
    "account band karwana hai purana, naya khulwaya hai",
    "pendrive mein daal do photos, laptop pe dekh lenge",
    "uske naam pe ghar ki registry hogi, papa ne bola",
    "sale deed ki copy lawyer ko bhej di",
    "bank locker ki chabi mummy ke paas hai",
    "farmhouse pe picnic chalo sunday ko",
    "commission kitna milega is deal pe? 2 percent standard hai",
    "gold biscuit nahi, chain lena hai shaadi ke liye",
    "kal se mera notice period start hai, naya offer letter aa gaya",
    "photo viral ho gayi uski dance wali, sab share kar rahe hain",
    "tera peecha nahi chhodunga jab tak treat nahi deta",
]

HINDI = [
    "कल शाम को घर आ जाना, मम्मी ने खीर बनाई है।",
    "दुकान का माल आ गया है, कल से बिक्री शुरू।",
    "वह इस दुकान का मालिक है।",
    "मालगाड़ी लेट है, स्टेशन पर इंतज़ार करो।",
    "शादी में लिफाफा कितना देना है?",
    "किसी को मत बताना, यह सरप्राइज़ है।",
    "डोडा जिले में बर्फबारी हुई।",
    "पोस्ता दाना हलवा बनाने में डालते हैं।",
    "बिक्री पर कमीशन दो प्रतिशत है।",
    "चाय पानी हो जाए?",
    "कल परीक्षा है, नोट्स कॉपी कर लेना।",
    "आपका ओटीपी किसी के साथ साझा न करें।",
    "केवाईसी अपडेट के लिए शाखा में जाएं।",
    "पिताजी के नाम पर रजिस्ट्री होगी।",
    "बैंक लॉकर की चाबी अलमारी में है।",
    "इस फिल्म में हीरो विलेन से कहता है कि दांव पर सब कुछ है।",
    "मोहर लगा कर फॉर्म जमा करो।",
    "नशा मुक्ति अभियान के तहत स्कूल में भाषण हुआ।",
    "घर छोड़ने से पहले गैस बंद करना।",
]

REGIONAL = [
    "আজ আলু পোস্ত রান্না হবে।",           # Bengali: aloo posto today
    "নাটক দেখতে যাব সন্ধ্যায়।",
    "இன்று மாலை கோவிலுக்கு போகலாம்.",     # Tamil: temple this evening
    "நாளை பள்ளி விடுமுறை.",
    "आज कट्ट्यावर भेटूया, चहा पिऊ.",       # Marathi: meet at the katta, have tea
    "उद्या शाळेला सुट्टी आहे.",
    "ਅੱਜ ਮੀਂਹ ਪੈ ਰਿਹਾ ਹੈ।",                  # Punjabi: it's raining
]

OFFICE = [
    "Please find attached the quarterly report for review. This document is confidential.",
    "Strictly confidential: board meeting minutes, internal use only, do not distribute.",
    "Kindly sign the NDA (non-disclosure agreement) and return a scanned copy.",
    "Please share a signature scan for the vendor onboarding form.",
    "We are migrating the customer database to the new server tonight; expect downtime.",
    "The client database backup completed successfully at 02:00.",
    "Please copy to pendrive the training videos for the field team.",
    "Copy to USB the installer and hand it to the IT desk.",
    "I pushed the source code to the repository; please review the pull request.",
    "Login to the admin panel and reset the user's password.",
    "Kill the process and restart the service; the server is dead since morning.",
    "Run kill -9 on the stuck worker, then clear the cache.",
    "Our competitor launched a new product; marketing will share a note.",
    "Congratulations on your offer letter! Joining date is 1st April.",
    "Resignation letter received; notice period is 60 days as per policy.",
    "The printer cartridges are empty; order two black cartridges.",
    "The training camp for the cricket team starts next Monday.",
    "The event handler throws an exception when the module is loaded.",
    "Target location for the new branch is Pune; finance will approve.",
    "The operation was successful and the patient is recovering.",
    "Please install AnyDesk so IT support can fix your laptop remotely.",
    "Use TeamViewer for the remote session; share the ID with the helpdesk.",
    "Screen share the dashboard during the call please.",
    "Please turn on your camera for the interview panel.",
    "The video call recording is available on the shared drive.",
    "Tender documents for the road work order are uploaded on the portal.",
    "The contractor's bill pass is pending approval from accounts.",
    "Transfer posting orders for the district have been issued.",
    "We use CCleaner on lab machines every Friday as per IT policy.",
    "Clear browsing history on the shared kiosk after each session.",
    "Upload the files via WeTransfer, the attachment is too large for e-mail.",
    "The GPS tracker on the delivery van shows it reached the warehouse.",
    "I put an AirTag on my keys because I keep losing them.",
    "This rubber stamp approval process slows everything down.",
    "Please verify the certificate; the browser warns about a fake certificate on the test server.",
    "Payment gateway charges a commission per transaction of 1.8%.",
    "Transfer the amount to another account and send me the reference.",
    "Please create a second account for the intern with read-only access.",
    "Hidden app icons can be restored from the launcher settings.",
    "The timer circuit in the science project uses a 555 IC.",
    "Remember to buy you a phone charger? I will recharge your phone plan tonight.",
]

HEALTH_SCHOOL_GAMES = [
    "Doctor prescribed tramadol for two days after the surgery, then paracetamol.",
    "Grandma takes alprazolam at night as prescribed by the psychiatrist.",
    "The cough syrup with codeine needs a prescription; the chemist asked for it.",
    "The vet used ketamine as anaesthesia for the dog's surgery.",
    "This exam will kill me, I haven't studied anything.",
    "If you tell me the ending of the movie I'll kill you!",
    "You are dead meat if mom finds out about the broken vase.",
    "How old are you turning this year? Party at my place!",
    "Are you alone at the office? Can you check the courier?",
    "Send me a pic of the menu card please.",
    "BGMI tonight? I'll take the AK and throw a grenade at the end zone.",
    "That smack on the table made everyone jump during the debate.",
    "The film's villain demands ransom after the kidnapped heiress escapes.",
    "News: police seized ganja near the highway, two arrested.",
    "Opium wars were a turning point in Chinese history - read chapter 4.",
    "Students learnt about the Narcotic Drugs and Psychotropic Substances Act in civics.",
    "Fantasy cricket contest: create your team before the toss.",
    "The odds of rain tomorrow are high; carry an umbrella.",
    "Session 2 of the workshop begins after lunch.",
    "Refer and earn: invite friends to the library app and get a free book.",
    "Casino Royale is my favourite Bond film.",
    "Weekend trip: Goa beaches, no casino, only food.",
    "Bonus points for completing the assignment early.",
    "The packet of chips costs 20 rupees.",
    "Delete this chat later, it has the surprise gift list.",
    "Our little secret: I ate the last laddoo.",
    "The hydro power plant visit is scheduled for the science club.",
    "The match was fixed for Sunday morning at the school ground.",
    "She bought gold jewellery for the wedding.",
]


def docs() -> list[tuple[str, str]]:
    pools = {"bank": BANK, "family": FAMILY_HINGLISH, "hindi": HINDI, "regional": REGIONAL, "office": OFFICE,
             "misc": HEALTH_SCHOOL_GAMES}
    out = []
    for name, pool in pools.items():
        for i, s in enumerate(pool):
            out.append((f"{name}-{i:03d}", s))
    # composed documents (e-mail threads, chat exports) - deterministic
    rng = random.Random(20241218)
    everything = [s for p in pools.values() for s in p]
    for k in range(300):
        n = rng.randint(3, 8)
        out.append((f"mix-{k:03d}", "\n".join(rng.choice(everything) for _ in range(n))))
    return out
