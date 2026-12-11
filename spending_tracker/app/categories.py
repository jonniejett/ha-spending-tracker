"""
How purchases get sorted into groups and categories.

Order of checks for each purchase:
  1. Your own choice for that purchase or that store (set in the app)
  2. Store-name rules below (e.g. anything with "verizon" -> House / Phone & Internet)
  3. Plaid's detailed category (e.g. FOOD_AND_DRINK_GROCERIES -> Groceries)
  4. Plaid's broad category
"""
import re

# The groups, in the order they're shown, with the categories inside each one
GROUPS = {
    "House": ["Mortgage", "Rent", "Electric & Gas", "Water", "Phone", "Internet & Cable", "Home Insurance",
              "Home Repairs & Furniture", "House (Other)"],
    "Car": ["Car Lease / Payment", "Car Insurance", "Gas (Car)", "Parking & Tolls", "Car Maintenance",
            "Uber & Taxis"],
    "Work Commute": ["Public Transit"],
    "Eating Out": ["Restaurants", "Fast Food", "Coffee", "Alcohol"],
    "Groceries": ["Groceries"],
    "Subscriptions": ["Apple One / iCloud", "Streaming", "Music", "Apps & Software", "Oportun Membership",
                      "Subscriptions (Other)"],
    "Shopping": ["Online Shopping", "Big Box Stores", "Clothing", "Electronics", "Gifts", "Pets",
                 "Convenience Stores", "Shopping (Other)"],
    "Travel": ["Flights", "Hotels", "Rental Cars", "Travel (Other)"],
    "Pay Later & Loans": ["Klarna", "Affirm", "Afterpay", "PayPal Pay in 4", "Walmart Pay Later",
                          "Pay Later (Other)", "Loans"],
    "Zelle & Venmo": ["Zelle & Venmo"],
    "Health & Personal": ["Pharmacy", "Doctors & Medical", "Gym", "Hair & Beauty", "Laundry"],
    "Kids & Family": ["Childcare", "Education", "Kids"],
    "Entertainment": ["Outings & Events", "Video Games", "Lottery & Gambling", "Entertainment"],
    "Other": ["Insurance (Other)", "Services", "Bank Fees", "Donations", "Taxes",
              "Government", "Other"],
}
SPECIAL = ["Income", "Transfer"]   # not counted as spending

GROUP_OF = {cat: g for g, cats in GROUPS.items() for cat in cats}

# ---------------------------------------------------------------------------
# 2. Store-name rules (lowercase words found in the store / description)
#    These win over Plaid's guess, because Plaid often files bills as "transfers".
# ---------------------------------------------------------------------------
NAME_RULES = [
    # Pay later and loans
    (r"klarna", "Klarna"),
    (r"affirm", "Affirm"),
    (r"afterpay", "Afterpay"),
    (r"paypal pay in 4|pay in 4|paypal credit", "PayPal Pay in 4"),
    (r"sezzle|zip\.co|quadpay|zip pay", "Pay Later (Other)"),
    (r"upstart|lendingclub|sofi loan|best egg|avant", "Loans"),
    # Payments you send people/businesses
    (r"zelle sent|^zelle\b|venmo", "Zelle & Venmo"),
    # House
    (r"mortgage|mtg pmt|roundpoint|mr\.? ?cooper|rocket mortgage|loandepot|newrez|shellpoint|pennymac|"
     r"freedom mortgage|home loan|lakeview loan|dovenmuehle|cenlar|nationstar|guild mortgage", "Mortgage"),
    (r"orange (&|and) rockland|o&r utilities|con ?ed|consolidated edison|national grid|pseg|"
     r"central hudson|nyseg|jcp&l|eversource|electric|energy", "Electric & Gas"),
    (r"suez|veolia|water|village of nyack", "Water"),
    (r"fios|optimum|altice|spectrum|xfinity|comcast|cablevision|starlink", "Internet & Cable"),
    (r"verizon|t-mobile|at&t|cricket|mint mobile|google fi|visible|boost mobile|metro by t", "Phone"),
    (r"home depot|lowe'?s|ikea|wayfair|ace hardware|bed bath", "Home Repairs & Furniture"),
    # Car
    (r"toyota (financial|motor credit)|honda financial|american honda|nissan (motor|infiniti) |"
     r"gm financial|ford credit|hyundai (motor )?finance|kia (motors )?finance|ally (auto|financial)|"
     r"bmw financial|mercedes-benz financial|lexus financial|subaru motors finance|vw credit|"
     r"santander consumer|capital one auto|chase auto|car lease|auto lease|auto loan", "Car Lease / Payment"),
    (r"geico|progressive|state farm|allstate|liberty mutual|nationwide|farmers ins|travelers ins|"
     r"esurance|usaa|plymouth rock|nj ?m insurance|root insurance", "Car Insurance"),
    (r"e-?z ?pass|ezpass|\btolls?\b|parkmobile|spothero|parking|\bprk\b", "Parking & Tolls"),
    (r"\bshell\b|exxon|\bmobil\b|^bp$|\bbp |sunoco|citgo|speedway|gulf|valero|wawa fuel|quickchek|"
     r"costco gas|getty|delta gas|\bpmg\b", "Gas (Car)"),
    (r"uber(?! eats)|lyft|taxi", "Uber & Taxis"),
    (r"metro-?north|\bmta\b|coach usa|nj ?transit|\bpath\b|lirr|long island rail|amtrak|omny|"
     r"metrocard|rockland coaches|transport of rockland|tappan zee express|hudson link", "Public Transit"),
    (r"jiffy lube|valvoline|midas|pep boys|firestone|car wash|autozone|advance auto|napa", "Car Maintenance"),
    # Subscriptions
    (r"^max$|netflix|hulu|disney ?\+|disney plus|hbo|max\.com|paramount|peacock|apple ?tv|youtube ?tv|"
     r"youtube premium|sling|fubo|espn\+|prime video", "Streaming"),
    (r"spotify|apple music|pandora|sirius|audible|tidal", "Music"),
    (r"apple one|apple\.com/bill|itunes|icloud|google (storage|one)|microsoft|adobe|dropbox|openai|chatgpt|"
     r"anthropic|claude\.ai|github|1password|norton|mcafee", "Apps & Software"),
    (r"amazon prime|prime membership|costco membership|sam'?s club membership|patreon", "Subscriptions (Other)"),
    (r"surfshark|nordvpn|expressvpn|namecheap|godaddy|squarespace|wix\.com", "Apps & Software"),
    # Kids
    (r"kidsunited|kids united|abcmouse|teachers pay teachers|gymboree|kumon", "Kids"),
    # Entertainment
    (r"jackpocket|lottery|lotto|draftkings|fanduel|casino", "Lottery & Gambling"),
    (r"playstation|xbox|nintendo|steam games|steampowered|roblox|epic games", "Video Games"),
    (r"zoo\b|museum|dave ?& ?buster|cherry crest|amc |regal|cinema|bowling|six flags|legoland|"
     r"aquarium|trampoline|sky ?zone|mini golf|ticketmaster|stubhub|live nation", "Outings & Events"),
    # Food
    (r"uber ?eats|doordash|grubhub|seamless|postmates", "Restaurants"),
    (r"shoprite|stop ?& ?shop|aldi|foodtown|acme markets|trader joe|whole foods|wegmans|key food|"
     r"c-town|h ?mart|costco whse|bj'?s wholesale", "Groceries"),
    (r"starbucks|dunkin|coffee", "Coffee"),
]
NAME_RULES = [(re.compile(p), c) for p, c in NAME_RULES]

# ---------------------------------------------------------------------------
# 3. Plaid's detailed categories
# ---------------------------------------------------------------------------
DETAILED = {
    "LOAN_PAYMENTS_MORTGAGE_PAYMENT": "Mortgage",
    "LOAN_PAYMENTS_CAR_PAYMENT": "Car Lease / Payment",
    "LOAN_PAYMENTS_STUDENT_LOAN_PAYMENT": "Loans",
    "LOAN_PAYMENTS_PERSONAL_LOAN_PAYMENT": "Loans",
    "LOAN_PAYMENTS_OTHER_PAYMENT": "Loans",
    "LOAN_PAYMENTS_CREDIT_CARD_PAYMENT": "Transfer",
    "RENT_AND_UTILITIES_RENT": "Rent",
    "RENT_AND_UTILITIES_GAS_AND_ELECTRICITY": "Electric & Gas",
    "RENT_AND_UTILITIES_WATER": "Water",
    "RENT_AND_UTILITIES_SEWAGE_AND_WASTE_MANAGEMENT": "House (Other)",
    "RENT_AND_UTILITIES_OTHER_UTILITIES": "House (Other)",
    "RENT_AND_UTILITIES_INTERNET_AND_CABLE": "Internet & Cable",
    "RENT_AND_UTILITIES_TELEPHONE": "Phone",
    "ENTERTAINMENT_SPORTING_EVENTS_AMUSEMENT_PARKS_AND_MUSEUMS": "Outings & Events",
    "ENTERTAINMENT_VIDEO_GAMES": "Video Games",
    "ENTERTAINMENT_CASINOS_AND_GAMBLING": "Lottery & Gambling",
    "ENTERTAINMENT_OTHER_ENTERTAINMENT": "Entertainment",
    "HOME_IMPROVEMENT_FURNITURE": "Home Repairs & Furniture",
    "HOME_IMPROVEMENT_HARDWARE": "Home Repairs & Furniture",
    "HOME_IMPROVEMENT_REPAIR_AND_MAINTENANCE": "Home Repairs & Furniture",
    "HOME_IMPROVEMENT_SECURITY": "House (Other)",
    "HOME_IMPROVEMENT_OTHER_HOME_IMPROVEMENT": "Home Repairs & Furniture",
    "TRANSPORTATION_GAS": "Gas (Car)",
    "TRANSPORTATION_PARKING": "Parking & Tolls",
    "TRANSPORTATION_TOLLS": "Parking & Tolls",
    "TRANSPORTATION_TAXIS_AND_RIDE_SHARES": "Uber & Taxis",
    "TRANSPORTATION_PUBLIC_TRANSIT": "Public Transit",
    "GENERAL_SERVICES_AUTOMOTIVE": "Car Maintenance",
    "FOOD_AND_DRINK_RESTAURANT": "Restaurants",
    "FOOD_AND_DRINK_FAST_FOOD": "Fast Food",
    "FOOD_AND_DRINK_COFFEE": "Coffee",
    "FOOD_AND_DRINK_BEER_WINE_AND_LIQUOR": "Alcohol",
    "FOOD_AND_DRINK_GROCERIES": "Groceries",
    "FOOD_AND_DRINK_VENDING_MACHINES": "Fast Food",
    "FOOD_AND_DRINK_OTHER_FOOD_AND_DRINK": "Restaurants",
    "ENTERTAINMENT_TV_AND_MOVIES": "Streaming",
    "ENTERTAINMENT_MUSIC_AND_AUDIO": "Music",
    "GENERAL_MERCHANDISE_ONLINE_MARKETPLACES": "Online Shopping",
    "GENERAL_MERCHANDISE_SUPERSTORES": "Big Box Stores",
    "GENERAL_MERCHANDISE_DEPARTMENT_STORES": "Big Box Stores",
    "GENERAL_MERCHANDISE_DISCOUNT_STORES": "Big Box Stores",
    "GENERAL_MERCHANDISE_CLOTHING_AND_ACCESSORIES": "Clothing",
    "GENERAL_MERCHANDISE_ELECTRONICS": "Electronics",
    "GENERAL_MERCHANDISE_GIFTS_AND_NOVELTIES": "Gifts",
    "GENERAL_MERCHANDISE_PET_SUPPLIES": "Pets",
    "GENERAL_MERCHANDISE_CONVENIENCE_STORES": "Convenience Stores",
    "TRAVEL_FLIGHTS": "Flights",
    "TRAVEL_LODGING": "Hotels",
    "TRAVEL_RENTAL_CARS": "Rental Cars",
    "MEDICAL_PHARMACIES_AND_SUPPLEMENTS": "Pharmacy",
    "PERSONAL_CARE_GYMS_AND_FITNESS_CENTERS": "Gym",
    "PERSONAL_CARE_HAIR_AND_BEAUTY": "Hair & Beauty",
    "PERSONAL_CARE_LAUNDRY_AND_DRY_CLEANING": "Laundry",
    "GENERAL_SERVICES_CHILDCARE": "Childcare",
    "GENERAL_SERVICES_EDUCATION": "Education",
    "GENERAL_SERVICES_INSURANCE": "Insurance (Other)",
    "BANK_FEES_ATM_FEES": "Bank Fees",
    "GOVERNMENT_AND_NON_PROFIT_DONATIONS": "Donations",
    "GOVERNMENT_AND_NON_PROFIT_TAX_PAYMENT": "Taxes",
}
# 4. Broad categories
PRIMARY = {
    "INCOME": "Income",
    "TRANSFER_IN": "Transfer",
    "TRANSFER_OUT": "Transfer",
    "LOAN_PAYMENTS": "Loans",
    "RENT_AND_UTILITIES": "House (Other)",
    "HOME_IMPROVEMENT": "Home Repairs & Furniture",
    "TRANSPORTATION": "Uber & Taxis",
    "FOOD_AND_DRINK": "Restaurants",
    "GENERAL_MERCHANDISE": "Shopping (Other)",
    "TRAVEL": "Travel (Other)",
    "MEDICAL": "Doctors & Medical",
    "PERSONAL_CARE": "Hair & Beauty",
    "ENTERTAINMENT": "Entertainment",
    "GENERAL_SERVICES": "Services",
    "BANK_FEES": "Bank Fees",
    "GOVERNMENT_AND_NON_PROFIT": "Government",
}


APPLE_PLAIN = re.compile(r"^apple( services| one| inc\.?)?$")


def auto_category(t):
    """Pick a category for a purchase without any of your own choices."""
    name = (t.get("name") or "").lower()
    amount = t.get("amount", 0)
    primary_ = t.get("primary") or ""
    # Oportun is savings: money moving in/out isn't spending. Only the small monthly fee is.
    if "oportun" in name:
        return "Oportun Membership" if 0 < amount <= 1.50 else "Transfer"
    # Verizon can be phone or Fios internet: follow Plaid if it says internet/cable
    if "verizon" in name and t.get("detailed") == "RENT_AND_UTILITIES_INTERNET_AND_CABLE":
        return "Internet & Cable"
    # Walmart's pay-later payments come through as loan payments
    if "walmart" in name and primary_ == "LOAN_PAYMENTS" and amount > 0:
        return "Walmart Pay Later"
    # Apple's charges just say "Apple". The one that repeats every month is Apple One / iCloud.
    if t.get("recurring") and t.get("amount", 0) > 0 and APPLE_PLAIN.match(name.strip()):
        return "Apple One / iCloud"
    primary = t.get("primary") or ""
    # Money coming in to a credit card is a payment/refund, not a bill: don't match store rules on it
    if not (t.get("amount", 0) < 0 and primary in ("TRANSFER_IN", "INCOME")):
        for pattern, cat in NAME_RULES:
            if pattern.search(name):
                return finalize(cat, t)
    if t.get("detailed") in DETAILED:
        cat = DETAILED[t["detailed"]]
    else:
        cat = PRIMARY.get(primary, "Other")
    # A debit-card purchase that Plaid called a "transfer" is really spending
    if cat == "Transfer" and t.get("amount", 0) > 0 and name.startswith("visa dda pur") \
            and "deposit" not in name:
        cat = "Other"
    return finalize(cat, t)


PAY_LATER_AND_LOANS = set(GROUPS["Pay Later & Loans"])


def finalize(cat, t):
    """Last check after rules: money coming in from a loan or pay-later company isn't spending."""
    if cat in PAY_LATER_AND_LOANS and t.get("amount", 0) < 0:
        return "Transfer"
    return cat


def group_of(category, custom_groups=None):
    if category in SPECIAL:
        return category
    if custom_groups and category in custom_groups:
        return custom_groups[category]
    return GROUP_OF.get(category, "Other")
