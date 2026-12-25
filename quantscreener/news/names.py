"""Which companies a headline names.

Headlines say "Polycab" and "RVNL", not "Polycab India Limited" and "Rail
Vikas Nigam Limited". And companies share names: SBI Life and SBI Card are not
the State Bank of India, Reliance Power is not Reliance Industries, and a
broker that downgrades a stock is not itself in the news. So all names are
looked for at once, the longest first, along with the look-alikes that belong
to nobody we follow.
"""
from __future__ import annotations

import re
from functools import lru_cache

# how headlines call a company, where that isn't its registered name less "Limited" ("|" between names)
IN = {
    "360ONE": "360 one|360one", "ABB": "abb india|abb", "ABCAPITAL": "aditya birla capital|ab capital", "ACC": "acc ltd|acc limited|acc shares|acc cement",
    "ACUTAAS": "acutaas", "ADANIENSOL": "adani energy", "ADANIENT": "adani enterprises|adani group|adani", "ADANIGREEN": "adani green",
    "ADANIPORTS": "adani ports|apsez", "ADANIPOWER": "adani power", "AFFLE": "affle", "AMBER": "amber enterprises", "AMBUJACEM": "ambuja cements|ambuja cement|ambuja",
    "ANGELONE": "angel one", "APARINDS": "apar industries", "APLAPOLLO": "apl apollo", "APOLLOHOSP": "apollo hospitals|apollo hospital",
    "APOLLOTYRE": "apollo tyres|apollo tyre", "ARE&M": "amara raja", "ASHOKLEY": "ashok leyland", "ASIANPAINT": "asian paints|asian paint", "ASTRAL": "astral",
    "ATGL": "adani total gas|adani total", "ATHERENERG": "ather energy|ather", "AUBANK": "au small finance|au bank|au sfb", "AUROPHARMA": "aurobindo pharma|aurobindo",
    "AWL": "adani wilmar|awl agri", "AXISBANK": "axis bank", "BAJAJ-AUTO": "bajaj auto", "BAJAJFINSV": "bajaj finserv", "BAJAJHFL": "bajaj housing",
    "BAJAJHLDNG": "bajaj holdings", "BAJFINANCE": "bajaj finance", "BANDHANBNK": "bandhan bank", "BANKBARODA": "bank of baroda", "BANKINDIA": "bank of india",
    "BDL": "bharat dynamics", "BEL": "bharat electronics", "BELRISE": "belrise", "BEML": "beml", "BHARTIARTL": "bharti airtel|airtel", "BHARTIHEXA": "bharti hexacom",
    "BHEL": "bharat heavy electricals|bhel", "BIOCON": "biocon", "BLUESTARCO": "blue star", "BOSCHLTD": "bosch", "BPCL": "bharat petroleum|bpcl",
    "BRIGADE": "brigade enterprises|brigade group", "BRITANNIA": "britannia", "BSE": "bse ltd|bse limited|bse share price|bse shares|bse stock price",
    "CAMS": "computer age management", "CANBK": "canara bank", "CDSL": "cdsl|central depository", "CEMPRO": "cemindia", "CESC": "cesc", "CENTRALBK": "central bank of india",
    "CGCL": "capri global", "CGPOWER": "cg power", "CHENNPETRO": "chennai petroleum|chennai petro|cpcl", "CHOLAFIN": "cholamandalam investment|cholamandalam finance|chola finance|chola investment",
    "CHOLAHLDNG": "cholamandalam financial", "CIPLA": "cipla", "COALINDIA": "coal india", "COFORGE": "coforge", "COHANCE": "cohance", "COLPAL": "colgate-palmolive|colgate palmolive|colgate",
    "CONCOR": "container corporation|container corp|concor", "CREDITACC": "creditaccess", "CROMPTON": "crompton greaves|crompton", "CUB": "city union bank", "CUMMINSIND": "cummins india|cummins",
    "CUPID": "cupid", "DABUR": "dabur", "DATAPATTNS": "data patterns", "DEEPAKFERT": "deepak fertilisers|deepak fertilizers", "DELHIVERY": "delhivery", "DEVYANI": "devyani",
    "DIVISLAB": "divi's laboratories|divi's labs|divi's lab|divis laboratories|divis labs|divis lab|divi's", "DIXON": "dixon technologies|dixon tech|dixon", "DLF": "dlf",
    "DMART": "avenue supermarts|avenue supermart|dmart|d-mart", "DRREDDY": "dr reddy's|dr. reddy's|dr reddy|dr. reddy|dr reddys|dr. reddys", "EICHERMOT": "eicher motors|eicher|royal enfield",
    "ENRIN": "siemens energy", "ETERNAL": "eternal|zomato|blinkit", "EXIDEIND": "exide", "FORTIS": "fortis healthcare|fortis", "FSL": "firstsource", "GAIL": "gail",
    "GALLANTT": "gallantt", "GESHIP": "great eastern shipping|ge shipping", "GLENMARK": "glenmark", "GMDCLTD": "gujarat mineral development|gmdc", "GMRAIRPORT": "gmr airports|gmr airport|gmr",
    "GODFRYPHLP": "godfrey phillips", "GODREJCP": "godrej consumer", "GPIL": "godawari power", "GRASIM": "grasim", "GROWW": "groww", "GRSE": "garden reach|grse",
    "GVT&D": "ge vernova", "HAL": "hindustan aeronautics", "HAVELLS": "havells", "HBLENGINE": "hbl engineering|hbl power", "HCLTECH": "hcl technologies|hcl tech|hcltech", "HDBFS": "hdb financial",
    "HDFCAMC": "hdfc amc", "HDFCBANK": "hdfc bank", "HDFCLIFE": "hdfc life", "HEROMOTOCO": "hero motocorp|hero moto", "HEXT": "hexaware", "HFCL": "hfcl", "HINDALCO": "hindalco",
    "HINDCOPPER": "hindustan copper|hind copper", "HINDPETRO": "hindustan petroleum|hpcl", "HINDUNILVR": "hindustan unilever|hul", "HINDZINC": "hindustan zinc|hind zinc", "HSCL": "himadri",
    "HYUNDAI": "hyundai", "ICICIAMC": "icici prudential amc|icici prudential asset|icici pru amc|icici amc", "ICICIBANK": "icici bank", "ICICIGI": "icici lombard",
    "ICICIPRULI": "icici prudential life|icici pru life|icici prudential|icici pru", "IDBI": "idbi bank|idbi", "IDEA": "vodafone idea|voda idea", "IDFCFIRSTB": "idfc first bank|idfc first|idfc bank", "IFCI": "ifci",
    "IGL": "indraprastha gas", "IIFL": "iifl finance|iifl", "IKS": "inventurus|iks health", "INDHOTEL": "indian hotels|ihcl", "INDIANB": "indian bank", "INDIGO": "interglobe|indigo",
    "INDUSINDBK": "indusind bank|indusind", "INDUSTOWER": "indus towers|indus tower", "INFY": "infosys", "IOC": "indian oil corporation|indian oil corp|indianoil|iocl|indian oil shares|indian oil stock",
    "IRCTC": "irctc", "IREDA": "ireda", "IRFC": "irfc", "ITC": "itc", "ITCHOTELS": "itc hotels|itc hotel", "ITI": "iti ltd|iti limited|iti shares|iti share price", "JBMA": "jbm auto",
    "JINDALSTEL": "jindal steel", "JIOFIN": "jio financial|jio finance|jiofin", "JSWINFRA": "jsw infra|jsw infrastructure", "JSWSTEEL": "jsw steel", "JUBLFOOD": "jubilant foodworks|jubilant food",
    "JYOTICNC": "jyoti cnc", "KALYANKJIL": "kalyan jewellers|kalyan jeweller", "KARURVYSYA": "karur vysya", "KAYNES": "kaynes", "KEC": "kec international", "KEI": "kei industries",
    "KFINTECH": "kfin technologies|kfin tech|kfintech|kfin", "KIRLOSENG": "kirloskar oil", "KOTAKBANK": "kotak mahindra bank|kotak mahindra|kotak bank|kotak", "KPITTECH": "kpit tech|kpit", "LALPATHLAB": "lal pathlabs|lal pathlab",
    "LAURUSLABS": "laurus labs|laurus lab|laurus", "LENSKART": "lenskart", "LGEINDIA": "lg electronics", "LICHSGFIN": "lic housing|lic hfl",
    "LICI": "life insurance corporation|lic shares|lic share|lic stock|lic profit|lic net profit|lic results|lic q1|lic q2|lic q3|lic q4|lic ofs", "LODHA": "lodha|macrotech",
    "LT": "larsen & toubro|larsen and toubro|larsen|l&t", "LTF": "l&t finance", "LTM": "ltimindtree|lti mindtree|ltm shares|ltm share|ltm stock|ltm ltd|ltm limited", "LTTS": "l&t technology|l&t tech|ltts",
    "LUPIN": "lupin", "M&M": "mahindra & mahindra|mahindra and mahindra|m&m|mahindra", "M&MFIN": "mahindra & mahindra financial|mahindra and mahindra financial|mahindra finance|mahindra financial|m&m financial|m&m finance",
    "MAHABANK": "bank of maharashtra", "MANAPPURAM": "manappuram", "MARICO": "marico", "MARUTI": "maruti suzuki|maruti", "MAXHEALTH": "max healthcare", "MAZDOCK": "mazagon dock|mazagon|mazdock",
    "MCX": "multi commodity exchange|mcx shares|mcx share price|mcx stock", "MEESHO": "meesho", "MFSL": "max financial", "MOTHERSON": "samvardhana motherson|motherson",
    "MOTILALOFS": "motilal oswal financial|motilal oswal shares|motilal oswal share price|motilal oswal stock", "MPHASIS": "mphasis", "MRF": "mrf", "MRPL": "mangalore refinery|mrpl", "MTARTECH": "mtar tech|mtar",
    "MUTHOOTFIN": "muthoot finance", "NATCOPHARM": "natco", "NATIONALUM": "national aluminium|nalco", "NAUKRI": "info edge|naukri", "NAVINFLUOR": "navin fluorine|navin fluor", "NBCC": "nbcc",
    "NESTLEIND": "nestle", "NETWEB": "netweb", "NEULANDLAB": "neuland", "NHPC": "nhpc", "NLCINDIA": "nlc india|nlc", "NMDC": "nmdc", "NSDL": "nsdl", "NTPC": "ntpc", "NTPCGREEN": "ntpc green",
    "NUVAMA": "nuvama wealth|nuvama shares|nuvama share price|nuvama stock", "NYKAA": "nykaa|fsn e-commerce", "OFSS": "oracle financial", "OLAELEC": "ola electric", "ONESOURCE": "onesource",
    "ONGC": "oil and natural gas corp|oil & natural gas corp|ongc", "PATANJALI": "patanjali", "PAYTM": "paytm|one97|one 97", "PERSISTENT": "persistent systems", "PFC": "power finance corp|power finance corporation",
    "PGEL": "pg electroplast", "PHOENIXLTD": "phoenix mills", "PIDILITIND": "pidilite", "PINELABS": "pine labs", "PNB": "punjab national bank|pnb", "PNBHOUSING": "pnb housing", "POLICYBZR": "pb fintech|policybazaar",
    "POLYCAB": "polycab", "POWERGRID": "power grid corporation|power grid corp|power grid|powergrid", "POWERINDIA": "hitachi energy", "PRESTIGE": "prestige estates|prestige group",
    "PWL": "physicswallah|physics wallah", "RADICO": "radico", "RECLTD": "rec ltd|rec limited|rec shares|rec share|rec stock", "REDINGTON": "redington", "RELIANCE": "reliance industries|reliance|ril",
    "RRKABEL": "rr kabel|r r kabel|r.r. kabel", "RVNL": "rail vikas nigam|rail vikas|rvnl", "SAGILITY": "sagility", "SAIL": "steel authority", "SAILIFE": "sai life", "SAMMAANCAP": "sammaan capital",
    "SBICARD": "sbi cards|sbi card", "SBILIFE": "sbi life", "SBIN": "state bank of india|state bank|sbi", "SHRIRAMFIN": "shriram finance", "SIEMENS": "siemens", "SOLARINDS": "solar industries", "SRF": "srf",
    "SONACOMS": "sona blw|sona comstar", "SUNPHARMA": "sun pharmaceutical|sun pharma", "SUPREMEIND": "supreme industries", "SUZLON": "suzlon", "SWIGGY": "swiggy|instamart", "SYNGENE": "syngene", "SYRMA": "syrma",
    "TATACAP": "tata capital", "TATACHEM": "tata chemicals|tata chem", "TATACOMM": "tata communications|tata comm", "TATACONSUM": "tata consumer", "TATAELXSI": "tata elxsi", "TATAPOWER": "tata power",
    "TATASTEEL": "tata steel", "TATATECH": "tata technologies|tata tech", "TCS": "tata consultancy|tcs", "TDPOWERSYS": "td power", "TECHM": "tech mahindra|techm", "TIINDIA": "tube investments",
    "TITAN": "titan company|titan", "TMCV": "tata motors cv|tata motors commercial vehicles|tata motors commercial|tmcv|tata motors",
    "TMPV": "tata motors passenger vehicles|tata motors passenger|tata motors pv|tmpv|jaguar land rover|jlr|tata motors", "TORNTPHARM": "torrent pharma", "TRENT": "trent|zudio", "TVSMOTOR": "tvs motor|tvs motors",
    "ULTRACEMCO": "ultratech", "UNIONBANK": "union bank of india|union bank", "UNITDSPR": "united spirits|diageo india", "UPL": "upl ltd|upl limited|upl shares|upl share", "URBANCO": "urban company", "VAML": "vedanta aluminium metal|vedanta aluminium", "VBL": "varun beverages", "VEDL": "vedanta", "VEDPOWER": "vedanta power",
    "VMM": "vishal mega mart", "VOLTAS": "voltas", "WAAREEENER": "waaree energies|waaree", "WELCORP": "welspun corp", "WIPRO": "wipro", "WOCKPHARMA": "wockhardt", "YESBANK": "yes bank",
    "ZYDUSLIFE": "zydus life|zydus",
}
# Company names as they appear in US headlines. Ambiguous words (Target, Visa the travel document, "ups") are avoided; tickers are matched separately.
US = {
    "AAPL": "apple|iphone", "MSFT": "microsoft", "NVDA": "nvidia", "AVGO": "broadcom", "ORCL": "oracle", "CRM": "salesforce", "ADBE": "adobe", "AMD": "advanced micro devices|amd", "CSCO": "cisco", "ACN": "accenture",
    "IBM": "ibm", "QCOM": "qualcomm", "TXN": "texas instruments", "INTU": "intuit", "NOW": "servicenow", "AMAT": "applied materials", "MU": "micron", "INTC": "intel",
    "GOOGL": "alphabet|google|youtube|waymo", "META": "meta platforms|meta|facebook|instagram|whatsapp", "NFLX": "netflix", "DIS": "disney", "CMCSA": "comcast", "T": "at&t", "VZ": "verizon", "TMUS": "t-mobile",
    "AMZN": "amazon|aws", "TSLA": "tesla", "HD": "home depot", "MCD": "mcdonald's|mcdonalds", "NKE": "nike", "SBUX": "starbucks", "LOW": "lowe's|lowes", "BKNG": "booking holdings", "TJX": "tjx", "WMT": "walmart",
    "PG": "procter & gamble|p&g", "KO": "coca-cola", "PEP": "pepsico|pepsi", "COST": "costco", "PM": "philip morris", "MO": "altria", "MDLZ": "mondelez", "BRK-B": "berkshire", "JPM": "jpmorgan|jp morgan",
    "V": "visa inc", "MA": "mastercard", "BAC": "bank of america|bofa", "WFC": "wells fargo", "GS": "goldman sachs|goldman", "MS": "morgan stanley", "AXP": "american express|amex", "BLK": "blackrock", "C": "citigroup|citi",
    "SCHW": "charles schwab|schwab", "SPGI": "s&p global", "LLY": "eli lilly|lilly", "UNH": "unitedhealth", "JNJ": "johnson & johnson|j&j", "ABBV": "abbvie", "MRK": "merck", "PFE": "pfizer", "TMO": "thermo fisher",
    "ABT": "abbott", "DHR": "danaher", "AMGN": "amgen", "ISRG": "intuitive surgical", "GILD": "gilead", "CAT": "caterpillar", "GE": "general electric|ge aerospace", "HON": "honeywell", "UNP": "union pacific",
    "UPS": "united parcel", "RTX": "rtx|raytheon", "BA": "boeing", "DE": "deere", "LMT": "lockheed", "XOM": "exxon", "CVX": "chevron", "COP": "conocophillips", "NEE": "nextera", "DUK": "duke energy",
    "SO": "southern company", "PLD": "prologis", "AMT": "american tower", "LIN": "linde",
}
SHORT = {"IN": {s: n.split("|") for s, n in IN.items()}, "US": {s: n.split("|") for s, n in US.items()}}
# what only sounds like one of them: sister companies, a broker's or fund house's own brand, people, everyday phrases
NOT_THEM = {
    "IN": r"sbi (?:securities|mutual|mf|funds?|caps?|capital|general|research|payments?|amc|life|cards?)|state bank of (?!india)\w+|kotak (?:institutional|securities|neo|mutual|mf|amc|alternate|general|life|investment|private|mahindra (?:amc|life|general|mutual|asset))|uday kotak|"
          r"reliance (?:on|upon|power|infra\w*|capital|communications?|comm|home|naval|general|securities|nippon|group|adag|health|money)|anand mahindra|club mahindra|mahindra (?:life\w*|holidays?|logistics|universit\w+|cie|racing)|"
          r"adani (?:realty|foundation|universit\w+|wilmar|cements?)|itc (?:claims?|refunds?|rules?|reversals?|mismatch|availment|fraud)|(?:gst|fake|input tax credit|ineligible) \(?itc|(?:tds|gst)(?:,| and| &|/|-)? ?tcs|"
          r"tcs (?:rates?|rules?|credits?|collected|on (?:foreign|remittances?|lrs|overseas|luxury|sale))|indigo paints?|titan (?:biotech|intech|securit\w+|submersible)|trent (?:boult|bridge|alexander\w*)|"
          r"(?:reserve|central|state|exim|export-import|small industries development|industrial development|land development) bank of india|south indian bank|muthoot (?:microfin|fincorp|capital)|pnb (?:metlife|gilts|rock)|(?:first|home|washington|citizens) federal bank|federal bank of|"
          r"inox (?:green|clean|india|leisure|air)|pvr inox|jindal (?:stainless|saw|worldwide|poly\w*|drilling)|vedanta (?:aluminium|power|oil|iron|steel)|motherson wiring|glenmark life|sun pharma advanced|waaree renewable\w*|zydus wellness|"
          r"wipro (?:consumer|lighting|enterprises|ge)|nmdc steel|iifl (?:securities|capital|wealth|samasta)|idbi (?:capital|trusteeship)|canara (?:robeco|hsbc)|siemens (?:healthineers|gamesa)|sri aurobindo|bosch (?:home|rexroth)|"
          r"tata motors finance|power grid (?:failures?|collapses?|outages?|operators?)|groww (?:mutual|amc|mf)|jio (?:financial|platforms)(?= services ipo)|angel one (?:mutual|amc)|hdfc bank (?:mutual|securities)|eternal (?:flame|love|youth)",
    "US": r"(?:u\.?s\.?|american|israeli|ukrainian|russian|british|western|military|foreign|chinese|iranian) intel|intel (?:agenc\w+|officials?|reports? (?:says?|shows?|suggests?)|assessments?|community|chiefs?|committee|sharing|leaks?)|oracle of omaha|"
          r"amazon (?:rain ?forest|basin|river|deforestation|jungle|tribes?)|merck kgaa|(?:greg|gov\.?|governor|texas gov\.?|tony) abbott|citi (?:field|bikes?|open)|apple (?:pie|cider|juice|orchards?|hospitality)|meta (?:description|tags?)|"
          r"s&p global (?:pmi|flash|manufacturing|services|ratings?|composite|market intelligence|mobility|commodity)|nike missile|disney ?world weather",
}
# written in capitals these are tickers; in small letters, or for an exchange, they are not the company
_CAPS = {"IN": {"BoB": "BANKBARODA", "BOB": "BANKBARODA", "BoI": "BANKINDIA", "BOI": "BANKINDIA", "UBI": "UNIONBANK", "REC": "RECLTD", "IOC": "IOC", "LTIM": "LTM"}, "US": {}}
_NOT_TICKERS = {"IDEA", "OIL", "BSE", "MCX", "ITI", "LTM", "CUB", "ACC"}
# the houses whose opinions make headlines about others
HOUSES = {"KOTAKBANK", "SBIN", "HDFCBANK", "ICICIBANK", "AXISBANK", "IDBI", "MOTILALOFS", "NUVAMA", "ANANDRATHI", "360ONE", "ANGELONE", "IIFL", "GROWW", "JIOFIN", "HDFCAMC", "GS", "MS", "JPM", "C", "BAC", "WFC", "SCHW", "BLK", "SPGI"}
_WORDS = r"(?:'s)?(?: (?!among\b|top\b|best\b|and\b)[\w&.'-]+){0,3}?"
CALL = re.compile(rf"^{_WORDS} (?:(?:up|down)grades?|initiates?|reiterates?|recommends?|double[- ]upgrades?|turns (?:bullish|bearish|positive|negative|cautious|neutral)|(?:cuts?|raises?|hikes?|lifts?|slashes?|trims?|"
                  r"lowers?|boosts?|ups|retains?|maintains?|sets?|keeps?)\b[^,;:|]{0,60}?\b(?:price targets?|target prices?|targets? (?:on|for)|ratings?|stance|(?:buy|sell|hold|neutral|overweight|underweight|outperform|add|reduce) (?:call|on)))\b")
VIEW = re.compile(rf"^{_WORDS} (?:says?|sees?|expects?|predicts?|forecasts?|projects?|warns?|bets?|picks?|prefers?|likes?|lists?|names?|flags?|suggests?|pegs?|thinks?|believes?|estimates?|strategists?|economists?|analysts?)\b")
QUOTED = (re.compile(r"(?:\b(?:says?|said|according to|as per|per|by|from|at)|[:\-–—|]) ?$"), re.compile(r"^(?:$|\)| ?[-–—|]|'s (?:analysts?|economists?|strategists?|chief))"))
RATED_AT = re.compile(r"\b(?:targets?|ratings?|upgraded?|downgraded?|initiated|coverage|reiterated|maintained|(?:to|at) (?:buy|sell|hold|neutral|overweight|underweight|outperform|underperform|equal[- ]weight))\b[^,;:|]{0,30}?\b(?:at|by|from) $")
ELSEWHERE = re.compile(r"\b(?:nifty|sensex|stocks|markets?|gold|silver|crude|oil|rupee|dollar|gdp|inflation|economy|recession|rate (?:cuts?|hikes?)|fed|rbi|fomc|s&p 500|nasdaq|bitcoin|tariffs?|sectors?|earnings growth|treasur(?:y|ies)|yields?|pmi)\b")
OWN = re.compile(r"\b(?:shares|stock (?:price|falls?|rises?|jumps?|slips?)|(?:net )?profit|net interest|q[1-4]|results|deposits?|npas?|loan growth|branch(?:es)?)\b")
FAKE = re.compile(r"\b(?:fake|bogus|posing as|pretending to be|impersonat\w+)(?: an?)?(?: official| employee| officer| staff)?(?: of| from)? $")  # a fraud in a bank's name isn't the bank's
_SUFFIXES = re.compile(r"(?:\b(?:limited|ltd\.?|co\.?|company|corporation|corp\.?|inc\.?)|\(india\))\s*$")
PAPER = re.compile(r"\s+[-|–] [^-|–]{2,60}$")  # Google News ends a headline with who wrote it
_SAME = str.maketrans({"’": "'", "‘": "'", "é": "e", "É": "E", "\u00a0": " ", "–": "-", "‑": "-"})


def headline(title: str, source: str = "") -> str:
    """The headline without the paper's name: a report by Kotak Neo is not about Kotak Bank."""
    return PAPER.sub("", title) if source.startswith("Google News") else title


def name_aliases(names: dict[str, str], known: dict[str, list[str]], market: str = "IN") -> dict[str, list[str]]:
    """How headlines may call the companies not in `known`: their registered name less its
    ending ("Federal Bank Ltd." -> "federal bank") and the short names above. A single short
    word is left out, as it matches too much: such a company is only found by its ticker."""
    out = {}
    for sym, name in (names or {}).items():
        if sym in known:
            continue
        got = list(SHORT.get(market, {}).get(sym, []))
        if name and name != sym:
            n = name.translate(_SAME).lower().strip()
            for _ in range(4):
                n = _SUFFIXES.sub("", n).strip(" .,&")
            n = re.sub(r"^the\s+", "", n)
            if (len(n.split()) >= 2 or len(n) >= 7) and n not in got:
                got.append(n)
        out[sym] = got
    return out


class Names:
    """Finds the companies of `aliases` ({symbol: names}) in a headline."""

    def __init__(self, market: str, aliases: dict[str, list[str]]):
        self.market, self.aliases, self.by = market, aliases, {}
        for sym, ns in aliases.items():
            for n in ns:
                self.by.setdefault(n, []).append(sym)
        others = {n for s, ns in SHORT.get(market, {}).items() if s not in aliases for n in ns}  # known, but not followed: nobody's headline
        words = sorted(set(self.by) | others, key=len, reverse=True)
        longer = "|".join(re.escape(w) for w in words)
        self.rx = re.compile(rf"(?<![a-z0-9])(?<![a-z]-)(?:{'|'.join(x for x in (NOT_THEM.get(market), longer) if x)})(?![a-z0-9])(?!-(?!led\b)[a-z])")
        caps = {s: s for s in aliases if len(s) >= 3 and s.isupper() and s not in _NOT_TICKERS} if market == "IN" else {}
        caps |= {c: s for c, s in _CAPS.get(market, {}).items() if s in aliases}
        self.caps = caps
        self.caps_rx = re.compile(rf"(?<![A-Za-z0-9&-])(?:{'|'.join(re.escape(c) for c in sorted(caps, key=len, reverse=True))})(?![A-Za-z0-9&])") if caps else None

    def find(self, text: str) -> list[tuple[int, int, list[str]]]:
        """[(start, end, symbols)] of every known name in the text; no symbols for a look-alike."""
        t = text.translate(_SAME)
        low = "".join(c.lower() if len(c.lower()) == 1 else c for c in t)
        got = [(m.start(), m.end(), self.by.get(m.group(), [])) for m in self.rx.finditer(low)]
        for m in self.caps_rx.finditer(t) if self.caps_rx else []:
            if not any(a < m.end() and m.start() < b for a, b, _ in got):
                got.append((m.start(), m.end(), [self.caps[m.group()]]))
        return sorted(got)

    def symbols(self, text: str) -> list[str]:
        """The companies the text is about, without a house that only gives its opinion of others."""
        got = self.find(text)
        low = text.translate(_SAME).lower()
        named = {s for _, _, ss in got for s in ss}
        out = set()
        for a, b, ss in got:
            if FAKE.search(low[:a]):
                continue
            for s in ss:
                if not (s in HOUSES and (low.startswith("-led", b) or self._opinion(low, a, b, bool(named - set(ss))))):
                    out.add(s)
        return [s for s in self.aliases if s in out]

    @staticmethod
    def _opinion(low: str, a: int, b: int, others: bool) -> bool:
        before, after = low[:a], low[b:]
        if CALL.search(after) or others and RATED_AT.search(before):  # "Accenture gets a price target lift at Citi on ..."
            return True
        about_others = (others or bool(ELSEWHERE.search(before + after))) and not OWN.search(before + after)
        return about_others and bool(VIEW.search(after) or QUOTED[0].search(before) and QUOTED[1].search(after))

    def blank(self, text: str) -> str:
        """The text without company names: "Bank of Baroda" says nothing about banks."""
        for a, b, _ in reversed(self.find(text)):
            text = text[:a] + "·" + text[b:]
        return text

    def looks_like(self, text: str, sym: str) -> bool:
        low = text.translate(_SAME).lower()
        return any(n in low for n in self.aliases.get(sym, []))


@lru_cache(maxsize=16)
def _names(market: str, key: tuple) -> Names:
    return Names(market, {s: list(ns) for s, ns in key})


def names_for(market: str, aliases: dict[str, list[str]] | None = None) -> Names:
    aliases = aliases or SHORT.get(market, SHORT["IN"])
    return _names(market, tuple((s, tuple(ns)) for s, ns in aliases.items()))
