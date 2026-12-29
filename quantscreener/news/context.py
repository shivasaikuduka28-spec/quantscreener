"""Why a stock may have moved: its own headlines, its sector's, and what the
company told the exchange. Works without any AI key.

Two gaps this closes. A headline about "PSU banks" names no stock, so it used
to reach none of the state-run banks it was about; here it reaches all of them.
And companies must tell NSE about results, orders, penalties and resignations
the moment they happen, often before a newspaper does.
"""
from __future__ import annotations

import logging
import re
from datetime import datetime, timedelta

from .names import PAPER
from .papers import generated, newsroom

log = logging.getLogger(__name__)

PSU_BANKS = {"SBIN", "PNB", "BANKBARODA", "CANBK", "UNIONBANK", "INDIANB", "BANKINDIA", "MAHABANK", "IOB", "UCOBANK", "CENTRALBK", "PSB"}
PRIVATE_BANKS = {"HDFCBANK", "ICICIBANK", "AXISBANK", "KOTAKBANK", "INDUSINDBK", "YESBANK", "FEDERALBNK", "IDFCFIRSTB", "BANDHANBNK", "RBLBANK", "CUB",
                 "KARURVYSYA", "KTKBANK", "SOUTHBANK", "DCBBANK", "TMB", "J&KBANK", "CSBBANK", "IDBI"}  # the RBI has counted IDBI as private since 2019
SMALL_FINANCE = {"AUBANK", "UJJIVANSFB", "EQUITASBNK", "JSFB", "SURYODAY", "UTKARSHBNK", "ESAFSFB", "CAPITALSFB"}
OIL_MARKETING = {"IOC", "BPCL", "HINDPETRO"}
DEFENCE = {"HAL", "BEL", "BDL", "MAZDOCK", "COCHINSHIP", "GRSE", "BEML", "DATAPATTNS", "ZENTEC", "PARAS", "SOLARINDS", "ASTRAMICRO", "MTARTECH"}
RAIL = {"IRFC", "RVNL", "IRCON", "RITES", "IRCTC", "RAILTEL", "TITAGARH", "TEXRAIL", "JWL", "CONCOR"}

# "Tata Steel shares" is a company: only plural or plainly collective words make a group
_S = r"(?: stocks| sector| index| companies| firms| majors| makers| exporters| players)"
# (what the group is called, headlines about it, members by symbol or by NSE's industry name)
GROUPS_IN = (
    ("PSU banks", r"\bpsu[- ]banks?\b|\bpublic[- ]sector (?:banks?|lenders?)\b|\bstate[- ](?:run|owned) (?:banks?|lenders?)\b|\bpsb(?:s| shares| stocks)\b", PSU_BANKS),
    ("private banks", r"\bprivate(?:[- ]sector)? (?:banks?|lenders?)\b", PRIVATE_BANKS | SMALL_FINANCE),
    ("banks", r"\bbanking (?:stocks|shares|sector|index)\b|\bbank stocks\b|\bbank nifty\b|\bnifty bank\b", PSU_BANKS | PRIVATE_BANKS | SMALL_FINANCE),
    ("IT companies", r"\bnifty it\b|\bit(?: shares|" + _S[3:] + r"\b(?! return)|\b(?:software|tech)(?: exporters| services)\b", r"^it$|information technology"),
    ("drug makers", r"\bpharma(?:ceutical)?" + _S + r"\b|\bnifty pharma\b|\bdrug ?makers?\b|\bpharma tariffs?\b", r"health|pharma"),
    ("car makers", r"\bauto(?:mobile)?" + _S + r"\b|\bnifty auto\b|\bcar ?makers?\b|\bautomakers?\b", r"auto"),
    ("metal companies", r"\b(?:metal|steel|aluminium)" + _S + r"\b|\bnifty metal\b|\bsteel ?makers?\b", r"metal"),
    ("property developers", r"\b(?:realty|real estate)" + _S + r"\b|\bnifty realty\b", r"realty|real estate"),
    ("consumer goods companies", r"\bfmcg(?: shares|" + _S[3:] + r"\b|\bnifty fmcg\b", r"fmcg|fast moving"),
    ("oil marketing companies", r"\bomcs?\b|\boil marketing\b|\bfuel retailers?\b", OIL_MARKETING),
    ("power companies", r"\bpower" + _S + r"\b", r"^power"),
    ("cement companies", r"\bcement" + _S + r"\b", r"construction materials"),
    ("telecom companies", r"\btelecom" + _S + r"\b|\btelcos?\b", r"telecom"),
    ("defence companies", r"\bdefen[cs]e" + _S + r"\b", DEFENCE),
    ("railway companies", r"\brail(?:way)?" + _S + r"\b", RAIL),
)

# events that are bad news whatever the price did that day
BAD = re.compile(r"\b(?:frauds?|scam|probe[ds]?|raid(?:s|ed)?|default(?:s|ed)?|downgrad\w+|bans?|banned|penalt(?:y|ies)|show[- ]cause|insolvency|forensic|whistle-?blower|"
                 r"resign(?:s|ed|ation)|quits|steps down|(?:product|vehicle|drug|voluntary|nationwide) recall|recall(?:s|ed|ing)?(?=[^.;:]{0,60}?\b(?:units?|vehicles?|cars?|suvs?|"
                 r"bikes?|scooters?|motorcycles?|products?|drugs?|medicines?|medications?|tablets?|capsules?|injections?|syringes?|vials?|bottles?|packs?|cartons?|tubes?|lots?|batch(?:es)?|generics?)\b)|import alert|form 483|lawsuit|sues|sued|net loss|widens? loss|cuts? (?:guidance|outlook|target)|"
                 r"profit (?:falls|drops|slumps|plunges|declines|tumbles|sinks)|misses? estimates|below estimates|curbs|sanctions)\b", re.I)
RELIEF = re.compile(r"clean chit|quash|sets? aside|relief|dismiss|settles?\b|acquit|no (?:evidence|wrongdoing)|\bdenies\b|ex-(?:split|bonus|dividend|demerger)|demerger|stock split", re.I)
UP = re.compile(r"\b(?:surges?|soars?|rall(?:y|ies|ied)|jumps?|zooms?|rebounds?|recovers?|bounces? back|(?:rises?|gains?|climbs?|advances?|up(?! to\b))\b[^,;:|]{0,12}?\b(?:[2-9]|[1-9]\d)(?:\.\d+)? ?(?:%|per ?cent|pc\b))", re.I)
DOWN = re.compile(r"\b(?:plunges?|crash(?:es|ed)?|tumbles?|slumps?|tanks?|sinks?|nosedives?|hammered|sell-?off|heavy selling|(?:falls?|fell|drops?|slides?|slips?|declines?|sheds?|loses?|down)\b"
                  r"[^,;:|]{0,12}?\b(?:[2-9]|[1-9]\d)(?:\.\d+)? ?(?:%|per ?cent|pc\b))", re.I)
EITHER_WAY = (re.compile(r"\b(?:ris(?:es?|ing)|rose|gain(?:s|ed|ing)?|climb(?:s|ing)?|advanc(?:es?|ing)|up(?! to\b)|surg(?:es?|ing)|soar(?:s|ing)?|rall(?:y|ies|ying)|jump(?:s|ing)?|zoom(?:s|ing)?)\b", re.I),
              re.compile(r"\b(?:fall(?:s|ing)?|fell|drop(?:s|ping)?|slid(?:es?|ing)|slip(?:s|ping)?|declin(?:es?|ing)|shed(?:s|ding)?|los(?:es?|ing)|down|sink(?:s|ing)?|tumbl(?:es?|ing)|slump(?:s|ing)?|plung(?:es?|ing)|crash(?:es|ing)?|tank(?:s|ing)?)\b", re.I))
# a stock named in a market report or a broker's list, and a bank's economists on the economy, are not news about the company
WRAP = re.compile(r"\bsensex\b|\bstock market\b|\bclosing bell\b|\bstocks? to (?:buy|watch|avoid)\b|\b(?:stock|share) (?:picks?|ideas?|recommendations?)\b|"
                  r"\btop picks?\b|\bpicks \d+\b|\b(?:among|these|top|best) \d+ (?:[\w-]+ ){0,3}stocks\b|\b\d+ (?:[\w-]+ ){0,3}stocks (?:where|with|that|to|for|on|hit\w*|touch\w*|at)\b|\bbuy,? sell,? or hold\b|\bdow\b|\bwall street\b|"
                  r"\b(?:top|biggest|major) (?:gainers?|losers?|movers?)\b|\bgainers? (?:and|&|,) losers?\b|\b(?:buzzing|trending) stocks\b|\bstocks in (?:news|focus)\b|"
                  r"\bmarket (?:wrap|live|highlights|closing)\b|\b(?:share|stock) price (?:highlights|history|live|today|updates?|chart)\b|"
                  r"\bnifty(?: 50)?\b(?! (?:psu|bank|private|it|auto|pharma|metal|realty|fmcg|energy|oil|media|financial|healthcare))", re.I)
ECONOMY = re.compile(r"\b(?:ipo|pay commission|gdp|rupee|inflation|repo|economy|economic|forex|emis?|rbi|fed|fiscal|budget|imports?|exports?|rate (?:hikes?|cuts?|pause)|\d+[- ]bps)\b", re.I)
COMPANY = re.compile(r"\b(?:shares?|stock|profit|results?|loan (?:book|growth)|deposits?|npas?|stake)\b", re.I)
ANALYSTS = re.compile(r"\b(?:research|securities|mutual fund)\b", re.I)
# a sector's fall is a warning only when the headline says what caused it: the price already tells the rest
CAUSE = re.compile(r"\b(?:after|as|amid|following|over(?! (?:\d|₹|rs\b|(?:an?|one|two|three|four|five|six|half|the (?:last|past)) (?:\w+ )?(?:sessions?|days?|weeks?|months?|years?|decades?)\b))|due to|on(?! (?:\w+day\b|(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)|\d)))\b", re.I)
SAID = re.compile(r"\b(?:after|as|amid|despite)\b", re.I)  # what happened comes before it, why after
# "pension liabilities hit PSU bank stocks", "a proposed bill lifts lenders": the cause comes first
_PRICES = r"\b[^,;:|]{0,40}?\b(?:stocks?|shares?|banks?|lenders?|index|markets?)\b"
HITS = re.compile(r"\b(?:hits?(?! (?:an? |its |new |fresh |yet |another )*(?:record|all-time|life-?time|multi|upper|lower|day|high|low|[\d₹]|rs\b))|drags?|dents?|weighs? on|spooks?|pressures?|batters?|hammers?|rattles?)" + _PRICES, re.I)
LIFTS = re.compile(r"\b(?:lifts?|boosts?|cheers?|buoys?|props? up)" + _PRICES, re.I)
# reports on the whole market; "Nifty Bank" and the like are about a sector
OPENING = re.compile(r"\bopen(?:s|ed|ing)?\b|\b(?:early|morning|opening) (?:trade|deals|session)\b|\bintraday\b", re.I)  # half a day's story
MILD = re.compile(r"\b(?:modest(?:ly)?|marginal(?:ly)?|slight(?:ly)?|flat|muted|unchanged|range-?bound)\b", re.I)
MARKET = {"IN": re.compile(r"\bsensex\b|\bnifty(?: 50)?\b(?! ?(?:psu|bank|private|it\b|auto|pharma|metal|realty|fmcg|energy|oil|media|financial|healthcare|mid|small|next|prediction|outlook))", re.I),
          "US": re.compile(r"\bs&p 500\b|\bwall street\b|\bdow\b|\bnasdaq\b|\bu\.?s\.? stocks\b", re.I)}
TIPS = re.compile(r"\b(?:predictions?|outlook|support|resistance|strategy|buy or sell|to watch|check (?:key|support|levels?))\b", re.I)
GUESS = re.compile(TIPS.pattern + r"|\?|\bgift nifty\b|\bfutures\b|\b(?:(?<!than )expected|likely|may|might|could|should|will|tomorrow|next week|check|(?:weak|strong|flat|muted|firm|soft|positive|negative|cautious) (?:start|opening))\b", re.I)
WHY = re.compile(CAUSE.pattern + r"|\bahead of\b", re.I)
OVER = re.compile(r"\b(?<!why )(?:is|are|can|could|will|should)\b[^?;|]*\b(?:rall|surg|jump|gain|ris|soar)\w*[^?;|]*\?", re.I)  # "is the rally over?" is no good news
ASKS = re.compile(r"\bwhy\b|\bwhat(?:'s|’s| is| has)? (?:driving|behind|fuel\w+|spook\w+|trigger\w+|sparked|led to)\b|\bhere(?:'s|’s) why\b|\breasons?\b|\bexplained\b|\bdecoded\b", re.I)  # the article says why
# another country's: "US bank stocks", a stock exchange's index
_THERE = r"(?:u\.?s\.?|american|european?|uk|british|swiss|german|chinese|china(?:'s|’s)|japan(?:ese|'s|’s)|(?:south )?korean?|asian|australian?|canadian|ghana(?:ian)?|nigerian?|kenyan?|pakistani?|bangladeshi?|sri lankan?|vietnam(?:ese)?|wall street(?:'s|’s)?)"
ABROAD = re.compile(rf"\b(?:gse|ngx|psx|kse|dsex?|nepse)\b|\b{_THERE} (?:[\w-]+ )?(?:banks?|lenders?|(?:banking|bank|pharma|auto|it|tech|metal|steel|realty|property|power|telecom|defen[cs]e) (?:stocks|shares|sector|index|majors|makers)|"
                    r"drug ?makers?|car ?makers?|automakers?|steel ?makers?|developers?)\b", re.I)
# what moves a whole market. "As IT and bank stocks drag" says which shares fell; "after the Fed's rate hike" says why
DRIVER = re.compile(r"\b(?:fed(?:'s|’s)?|fomc|powell|warsh|(?:interest |repo )?rates?(?! of)|inflation|cpi|jobs (?:data|report)|payrolls?|(?:bond )?yields?|treasur(?:y|ies)|crude|oil|opec|tariffs?|"
                    r"trade (?:deal|war|pact|uncertainty|tensions?|talks)|fiis?|fpis?|foreign (?:investors?|funds?|selling|outflows?|inflows?)|rupee|dollar|(?<!mixed )global (?:cues|headwinds|sell-?off|gloom|rout|rally|tensions)|"
                    r"geopolitic\w*|war|ceasefire|attacks?|iran|israel|russia|ukraine|china|taiwan|elections?|budget|gst|rbi|supreme court|\bsc\b|gdp|recession|earnings|profit[- ](?:booking|taking)|valuations?|"
                    r"ai (?:fears?|worries|trade|bubble|rout|boom))\b", re.I)
_WHO = r"\b(?:sensex|nifty(?: ?50)?|markets?|indices|equit(?:y|ies)|shares|stocks|dalal street|s&p 500|dow(?: jones)?|nasdaq|wall street)\b(?:(?!\b(?:on|as|after|amid|despite|following)\b)[^,;:|]){0,30}?"
MOVED = (re.compile(_WHO + r"\b(?:ris(?:e|es|ing)|rose|gain(?:s|ed)?|climb\w*|advanc\w+|up|surg\w+|soar\w*|rall(?:y|ies|ied)|jump\w*|zoom\w*|rebound\w*|recover\w*|higher)\b", re.I),
         re.compile(_WHO + r"\b(?:fall(?:s|ing)?|fell|drop\w*|slid\w*|slip\w*|declin\w+|shed\w*|los(?:e|es|ing|t)|down|sink\w*|sank|tumbl\w+|slump\w*|plung\w+|crash\w*|tank\w*|lower|sell-?off)\b", re.I))
# "Bank of India share price jumps 5%": something that trades on the exchange moved
TRADED = re.compile(r"\b(?:shares?|stocks?|scrip|index|sensex|nifty|markets?|banks)\b(?: prices?)?[^,;:|?]{0,25}?\b(?:ris(?:e|es|ing)|rose|gain(?:s|ed|ing)?|climb\w*|advanc(?:e|es|ed|ing)|surg\w+|soar\w*|rall(?:y|ies|ied|ying)|jump\w*|zoom\w*|rebound\w*|recover\w*|"
                    r"fall(?:s|ing)?|fell|drop\w*|slid\w*|slip\w*|declin\w+|sink\w*|sank|tumbl\w+|slump\w*|plung\w+|crash\w*|tank\w*|tumbl\w+|lower|higher|(?:up|down) (?:by |over |nearly |about |around )?\d)", re.I)
ELSEWHERE = re.compile(r"\badrs?\b|\bnyse\b|\bnasdaq\b|\bwall street\b|\bovernight\b|\bgift nifty\b", re.I)  # trades while India sleeps
# "iPhone 17 Pro at Rs 49,990? Check Reliance Digital Christmas offer" is an advert
# events that may move a stock, whichever way
EVENT = re.compile(r"\b(?:stake|(?:block|bulk) deals?|qip|offer for sale|ofs|rights issue|fund ?rais\w+|(?:de)?mergers?|acqui\w+|takeover|buyback|(?:wins?|bags?|secures?|large|new|mega) (?:\w+ ){0,3}?(?:orders?|contracts?|deals?)|"
                   r"bagg?ing|results?|earnings|profit|margins?|nim|guidance|(?:price|profit|growth) targets?|target prices?|downgrad\w+|upgrad\w+|penalt(?:y|ies)|fine[ds]?|sebi|cbi|enforcement directorate|(?:tax|gst|legal|show[- ]cause) (?:notice|demand)|"
                   r"court|verdict|msci|ftse|index (?:inclusion|exclusion|rejig)|lock-in|resign\w*|steps? down|quits|new (?:ceo|cfo|md)|terminat\w+|clawback|usfda|form 483|tariffs?|outages?|cyber\w*|unauthori[sz]ed|hack(?:s|ed|ers?|ing)?|(?:data|security) breach|strike|recall\w*|ex-dividend|bonus issue|stock split)\b", re.I)
# "as Coforge and Infosys lead the selloff", "after a record rally", "on NSE": prices and nothing behind them, unless the same words name something else
PRICES = re.compile(r"\b(?:leads?|led|leading|drags?|dragged|sell-?offs?|(?:declin|tumbl|plung|slump|crash|weaken|surg|soar|jump|rall|rebound|recover|climb|zoom|fall|drop|slip|shed|sink|tank|gain|touch|consolidat)\w*|fell|slides?|slid(?:ing)?|"
                    r"los(?:e|es|ing|t)|ris(?:e|es|ing)|rose|highs?|lows?|volumes?|streak|stocks?|shares?|sector|index|indices|markets?|nifty|sensex|nse|bse|bourses|d-street|dalal street|buying|selling|"
                    r"(?:\d+|two|three|four|five|six|several)[- ](?:sessions?|days?|weeks?|months?|years?))\b", re.I)
WHAT = re.compile(DRIVER.pattern + "|" + EVENT.pattern + r"|\b(?:demand|sales|exports?|imports?|spending|growth|deposits?|liabilit\w+|costs?|npas?|bad loans|provision\w*|drought|monsoon|rules?|norms?|ban|tax|dut(?:y|ies)|rulings?|orders?|laws?|"
                  r"bill|polic(?:y|ies)|probes?|frauds?|fears?|worries|concerns?|hopes?|jitters|reports?|packages?|waivers?|curbs?|deals?|(?<!share )(?<!stock )prices?|"
                  r"projects?|plans?|approv\w+|nod|launch\w*|pacts?|partnerships?|tie-?ups?|invest(?:s|ments?)|funding|promoters?|change hands)\b", re.I)
GOOD = re.compile(r"\bupgrad\w+|\b(?:hikes?|raises?|lifts?|ups|boosts?|increases?)\b[^,;:|]{0,45}?\btarget|\bturns? (?:bullish|positive)|\b(?:wins?|bags?|secures?)\b|\bprofit (?:rises|jumps|surges|soars|climbs|grows|doubles|zooms)|\bbeats?\b|\btargets?(?: price)?\b[^,;:|]{0,12}?\b(?:raised?|lift(?:ed)?|hiked?|boost(?:ed)?|increased?)\b", re.I)
POOR = re.compile(r"\bdowngrad\w+|\b(?:cuts?|lowers?|trims?|slash(?:es)?|reduces?)\b[^,;:|]{0,45}?\btarget|\btargets?(?: price)?\b[^,;:|]{0,12}?\b(?:cut|lowered|trimmed|slashed|reduced)\b|\bturns? (?:bearish|negative|cautious)", re.I)
# a date in the diary, not what came of it
DIARY = re.compile(r"\bto (?:hold|host|announce|report|release|publish|present|participate|webcast|attend|speak)\b|\bconference call\b|\b(?:earnings|results?) (?:date|preview|calendar|call|transcript)\b|\bwhat to expect\b", re.I)
# "up 27% in one month", "17% in November": a stretch of time, not a day. "Biggest fall in three years" is a day's
_MONTHS = r"(?:jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|aug(?:ust)?|sep(?:t(?:ember)?)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)"
PERIOD = re.compile(rf"(?:%|per ?cent|pc)!? (?:returns? )?(?:(?:in|over|within|during) (?:the )?(?:last |past |just )?(?:(?:an?|one|two|three|four|five|six|twelve|\d+) (?:weeks?|months?|years?)|(?:two|three|four|five|six|[2-9]|\d\d) (?:sessions|days))|in (?:20\d\d|{_MONTHS})\b|since \w+|"
                    r"so far\b|ytd\b|this (?:week|month|year)\b)|\b(?:fared|performed|gained|lost|returned) in 20\d\d\b|\b(?:weekly|monthly|yearly|annual) (?:gains?|loss(?:es)?|falls?|rise)\b", re.I)
# A share that is down 13% for the year, or could soar in the next, has done nothing today. What the
# business did over a quarter is another matter: that is how results are told.
_MOVE = (r"\b(?:ris(?:e[ns]?|ing)|rose|gain\w*|climb\w*|advanc\w+|up|surg\w+|soar\w*|rall(?:y|ies|ied|ying)|jump\w*|zoom\w*|rebound\w*|recover\w*|return(?:s|ed)?|"
         r"fall\w*|fell|drop\w*|slid\w*|slip\w*|declin\w+|shed\w*|los(?:e|es|ing|t)|down|sink\w*|sank|tumbl\w+|slump\w*|plung\w+|crash\w*|tank\w*|erosion)\b")
_GAP, _PCT = r"(?:(?!\bon\b)[^,;:|?!%]){0,22}?", r"\d[\d.,]*\+? ?(?:%|per ?cent\b|pc\b)"
_SPAN = (rf"\b(?:(?:in|over|within|during) (?:the )?(?:last |past |just )?(?:an?|one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|\d+)[- ]?(?:months?|years?|yrs?|quarters?|decades?)(?! (?:highs?|lows?|peaks?)\b)|"
         rf"in (?:the )?(?:(?:last|past|{_MONTHS}) )?(?:month|quarter|year)|in (?:cy ?)?20\d\d|in {_MONTHS}|since (?:{_MONTHS}|20\d\d|listing)|so far|ytd|year[- ]to[- ]date|this (?:month|quarter|year))\b")
STRETCH = re.compile(rf"{_MOVE}{_GAP}{_PCT}{_GAP}{_SPAN}|{_PCT}{_GAP}{_MOVE}{_GAP}{_SPAN}|{_MOVE}{_GAP}\b(?:in|into|for|by) (?:cy ?)?20\d\d\b|"
                     rf"\bdown\b{_GAP}{_PCT}{_GAP}\bfrom (?:[\w-]+ ){{0,3}}?(?:highs?|peaks?)\b|"
                     r"\b(?:can|could|may|might|should|would)\b[^;:|?!]{0,60}?\b(?:surg|soar|rall|jump|zoom|rebound|recover|ris[ei]|gain|climb)\w*[^,;:|?!]{0,40}", re.I)
JUMP = re.compile(rf"{_MOVE}{_GAP}({_PCT})|({_PCT}){_GAP}{_MOVE}", re.I)
SUBJECT = re.compile(r"\b(?:(?P<business>profit|pat|revenue|sales|income|earnings|ebitda|nii|margins?|deposits?|loans?|disbursements?|orders?|bookings?|exports?|imports?|volumes?|output|production|premiums?|aum|"
                     r"registrations|dispatches|deliveries|wholesales|subscribers|traffic|demand|growth|capex|costs?)|(?P<price>shares?|stocks?|scrip|index|market cap))\b", re.I)
PROMO = re.compile(r"\b(?:christmas|diwali|dussehra|festive|new year|republic day|independence day|black friday|cyber monday|prime day|big billion)\b[^.;:]{0,30}"
                   r"\b(?:offers?|sale|deals?|discounts?)\b|\bexchange bonus\b|\bbank discount\b|\bprice drop\b|\bbest (?:deals|phones|laptops)\b", re.I)

MATERIAL = re.compile(r"press release|outcome of board|financial result|acquisition|disposal|divest|merger|amalgam|arrangement|order|contract|credit rating|resign|cessation|"
                      r"change in (?:director|management|auditor)|action|litigation|dispute|regulatory|default|fraud|open offer|takeover|fund rais|preferential|qualified|buy ?back|"
                      r"bonus|split|clarification|news verification|movement in price|spurt|strike|lockout|capacity|commencement|agreement|business update|incident|disruption|update", re.I)
ROUTINE = re.compile(r"newspaper|trading window|certificate|esop|esos|esps|shareholders? meeting|investor meet|analyst|loss of|duplicate|depositor|record date|book closure|"
                     r"annual report|compliance|secretarial|voting result|scrutini", re.I)
FILING_DAYS, KEEP_PER_STOCK, FETCH_EVERY = 45, 8, 20 * 60
NEWS_DAYS = 37  # how far back headlines are used: the 23 sessions the search covers (lookup.py), with room for holidays


def group_members(sectors: dict[str, str]) -> dict[str, set[str]]:
    """{group: its stocks among those followed}, from symbols or NSE's industry names."""
    out = {}
    for name, _, who in GROUPS_IN:
        out[name] = {s for s, sec in sectors.items() if (s in who if isinstance(who, set) else re.search(who, sec or "", re.I))}
    return out


def about_groups(text: str) -> list[str]:
    """Which groups a headline is about (a narrower one hides the wider: "PSU banks" is not all banks)."""
    hits = [name for name, pat, _ in GROUPS_IN if re.search(pat, text, re.I)]
    if hits and ABROAD.search(text):
        return []
    if "PSU banks" in hits or "private banks" in hits:
        hits = [h for h in hits if h != "banks"]
    return hits


def _business(before: str) -> bool:
    """Whether a headline has just been talking of sales, profits and the like, and not of the price."""
    told = [x.lastgroup for x in SUBJECT.finditer(re.split(r"[;:|?!]| - ", before)[-1])]
    return bool(told) and told[-1] == "business"


def day_only(text: str) -> str:
    """A headline without what a share did over months or a year, or could yet do."""
    return STRETCH.sub(lambda m: m.group() if _business(text[:m.start()]) else " ", text)


def tone(it: dict, group: bool = False) -> int:
    """-1 or 1 when a headline is clearly bad or good news for whom it is about, else 0.
    For a group only its price move (or an AI's reading) says so: a fine on three
    banks is not bad news for every bank."""
    t = PAPER.sub("", it["title"])
    if RELIEF.search(t):
        return 0
    if BAD.search(t) and not group:
        return -1
    said = day_only(SAID.split(t, maxsplit=1)[0])  # "recovers after falling 5%"
    if len(it.get("symbols") or []) > 1 and all(w.search(said) for w in EITHER_WAY):
        return 0  # several companies moving different ways: the headline doesn't say which did what
    up, down = UP.search(said), DOWN.search(said)
    if bool(up) != bool(down):
        return 1 if up else -1
    # nothing plain in the words: an AI's reading counts, the word list's doesn't
    s, impact = it.get("sentiment") or 0.0, it.get("impact") or 0.0
    return 0 if it.get("scored_by") in (None, "lexicon") or abs(s) < 0.4 or impact < 0.5 else 1 if s > 0 else -1


PERCENT = re.compile(r"(\d{1,3}(?:\.\d+)?) ?(?:%|per ?cent\b|pc\b)", re.I)


def quoted(title: str) -> float | None:
    """The size of the move a headline gives: 0.05 for "falls 5% after a 20% rally"."""
    m = PERCENT.search(SAID.split(title, maxsplit=1)[0])
    return float(m.group(1)) / 100 if m else None


def another_days(size: float | None, day: float | None) -> bool:
    """Whether a headline's figure is far more than the price moved that day: it is a month's or a year's, or another stock's."""
    return size is not None and day is not None and size > 3 * abs(day) + 0.02


def news_of_the_day(it: dict, most: float | None = None) -> int:
    """tone() of a headline that names a stock, or 0 where it tells of a move that stock hasn't
    made in days: "among the year's worst, down up to 40%". `most` is its largest of late."""
    sign, t = tone(it), PAPER.sub("", it["title"])
    if not sign or most is None or BAD.search(t):
        return sign
    said = day_only(SAID.split(t, maxsplit=1)[0])
    m = JUMP.search(said)
    size = float(re.sub(r"[^\d.]", "", m.group(1) or m.group(2))) / 100 if m and not _business(said[:m.start()]) else None
    return 0 if another_days(size, most) else sign


def moved(title: str) -> int:
    """Which way a headline says prices went: 1 or -1, or 0 when it doesn't say or says both."""
    t = PAPER.sub("", title)
    up, down = bool(MOVED[0].search(t) or LIFTS.search(t)), bool(MOVED[1].search(t) or HITS.search(t))
    return 0 if up == down else 1 if up else -1


def view(title: str) -> int:
    """Which way brokers changed their mind about a company: 1 or -1, else 0."""
    t = PAPER.sub("", title)
    return bool(GOOD.search(t)) - bool(POOR.search(t))


def happened(title: str) -> bool:
    """Whether a headline reports an event that may move a stock: no date in the diary, no question."""
    t = PAPER.sub("", title)
    return bool(EVENT.search(t)) and "?" not in t and not DIARY.search(t)


def says_why(title: str, sector: bool = False) -> bool:
    """Whether a headline names what moved prices, and not just which shares moved with it. For a
    sector's news the sector has to be what was hit: "metal stocks drag index" gives no reason."""
    t = PAPER.sub("", title)
    first = HITS.search(t) or LIFTS.search(t)
    return bool(first and (not sector or about_groups(first.group()))) or caused(t)


def caused(text: str) -> bool:
    """Whether an "after", "as" or "on" in it is followed by more than prices (or by a few words cut short)."""
    after = [x for x in re.split(r"[;:|?!—–]| - ", text) for x in WHY.split(x)[1:]]
    return any(x.strip(" .,") and (WHAT.search(x) or not PRICES.search(x) and not re.fullmatch(r"\s*(?:\S+ ){0,3}\S*(?:\.\.\.|…)\s*", x)) for x in after)


def struck(title: str) -> int:
    """"Pension liabilities hit PSU bank stocks", "a proposed bill lifts lenders": -1 or 1 for the sector it happened to."""
    t = PAPER.sub("", title)
    return sum(way for w, way in ((HITS, -1), (LIFTS, 1)) if (m := w.search(t)) and about_groups(m.group()))


def own_news(title: str, financial: bool = False) -> bool:
    """Whether a headline that names a stock is about the company."""
    t = PAPER.sub("", title)
    if WRAP.search(t) or PROMO.search(t):
        return False
    return not financial or bool(BAD.search(t)) or not (ANALYSTS.search(t) or ECONOMY.search(t) and not COMPANY.search(t))


class Context:
    def __init__(self, news, store, m, provider):
        self.news, self.store, self.m = news, store, m
        self.fetch = getattr(provider, "filings", None) if m.id == "IN" else None
        self._recent: list[dict] | None = None

    # ------------------------------------------------------------ exchange filings
    def refresh(self, now: datetime) -> int:
        """Read what companies told the exchange since the last look (network I/O)."""
        self._recent = None
        if self.fetch is None:
            return 0
        key, have = f"filings:{self.m.id}", self.filings()
        looked = have.get("looked")
        if looked and (now - datetime.fromisoformat(looked)).total_seconds() < FETCH_EVERY:
            return 0
        start = max(datetime.fromisoformat(looked).date(), now.date() - timedelta(days=9)) if looked else now.date() - timedelta(days=9)
        items, n = have.get("items") or {}, 0
        while start <= now.date():  # a few days at a time: busy days run to a thousand filings
            end = min(start + timedelta(days=2), now.date())
            got = self.fetch(start, end)
            if got is None:
                break  # try again next time, from the same day
            for f in got:
                if f["symbol"] not in self.m.universe or not self.material(f):
                    continue
                mine = items.setdefault(f["symbol"], [])
                if any(x["time"] == f["time"] and x["subject"] == f["subject"] for x in mine):
                    continue
                mine.append({"time": f["time"], "subject": f["subject"], "text": self.short(f["text"]), "link": f.get("link")})
                n += 1
            start = end + timedelta(days=1)
        else:
            looked = now.isoformat()
        oldest = (now - timedelta(days=FILING_DAYS)).isoformat()
        items = {s: sorted((x for x in v if x["time"] >= oldest), key=lambda x: x["time"], reverse=True)[:KEEP_PER_STOCK] for s, v in items.items()}
        self.store.put(key, {"looked": looked, "items": {s: v for s, v in items.items() if v}})
        return n

    def filings(self) -> dict:
        return self.store.get(f"filings:{self.m.id}") or {}

    @staticmethod
    def material(f: dict) -> bool:
        subject = f.get("subject") or ""
        if ROUTINE.search(subject) or not MATERIAL.search(subject):
            return False
        # "General updates" are mostly routine: kept when the text says what happened
        return not re.search(r"^(?:general )?updates?$", subject.strip(), re.I) or bool(BAD.search(f.get("text") or "") or re.search(
            r"\border|contract|acqui|demand|tax|gst|plant|capacity|launch|approval|usfda|agreement|stake", f.get("text") or "", re.I))

    @staticmethod
    def short(text: str, n: int = 220) -> str:
        """The part after NSE's boilerplate ("X Limited has informed the Exchange about ...")."""
        t = re.sub(r"^.{0,120}?has (?:informed|submitted to|intimated) the exchange(?: about| regarding| that)?[ ,:-]*", "", (text or "").strip(), flags=re.I)
        t = t[:1].upper() + t[1:]
        return t if len(t) <= n else t[:n].rsplit(" ", 1)[0] + "…"

    # ------------------------------------------------------------ headlines
    def recent(self, days: int = NEWS_DAYS) -> list[dict]:
        """Stored headlines of the last weeks, newest first, each with the groups it is about."""
        if self._recent is None:
            since = (self.m.cal.now() - timedelta(days=days)).isoformat()
            rows = sorted(self.store.recent_news(self.m.id, since), key=lambda r: r["published"], reverse=True)
            tie = getattr(self.news, "retie", None) or (lambda r: r["symbols"])
            self._recent = [{**r, "symbols": syms, "groups": self._groups(r["title"], syms)} for r in rows if not generated(r["title"], r["source"]) for syms in [tie(r)]]
        return self._recent

    def _groups(self, title: str, syms: list[str]) -> list[str]:
        """The sectors a headline is about. "Axis Bank falls 2% as private banks slip" is about Axis Bank."""
        if self.m.id != "IN":
            return []
        names = getattr(self.news, "names", None)
        t = names.blank(title) if names else title
        return about_groups(SAID.split(t, maxsplit=1)[0] if len(syms) == 1 else t)

    def own(self, sym: str, it: dict, sectors: dict[str, str]) -> bool:
        """Whether a headline of the feed is about this company, not its sector or the market."""
        return self._about(sym, {**it, "groups": self._groups(it["title"], it.get("symbols") or [])}, sectors)

    @staticmethod
    def _about(sym: str, it: dict, sectors: dict[str, str]) -> bool:
        return not it["groups"] and own_news(it["title"], "financ" in (sectors.get(sym) or "").lower())

    def bad_news(self, symbols: list[str], sectors: dict[str, str], days: int = 3, moves: dict[str, float] | None = None) -> dict[str, dict]:
        """Stocks whose latest clear news is bad: {symbol: {title, date, sector, link}}.
        Its own latest clear headline decides; without one, its sector's does.
        `moves` is the most each price moved on one of those days."""
        since, members = (self.m.cal.now() - timedelta(days=days)).isoformat(), group_members(sectors) if self.m.id == "IN" else {}
        own, sector = {}, {}
        for it in self.recent():
            if it["published"] < since:
                break
            if it["groups"]:
                sign = tone(it, group=True) or struck(it["title"]) if len(it["groups"]) == 1 else 0  # "IT falls, banks rally" says nothing clear about either
                if sign < 0 and (WRAP.search(it["title"]) or not says_why(it["title"], sector=True)):
                    continue  # a market report, or a fall without a reason
                if sign > 0 and (PERIOD.search(it["title"]) or OVER.search(it["title"])):
                    continue
                if sign:
                    sector.setdefault(it["groups"][0], (sign, it, it["groups"][0]))
                continue
            for s in (it.get("symbols") or []) if tone(it) else []:
                sign = news_of_the_day(it, (moves or {}).get(s))
                if sign and self._about(s, it, sectors):
                    own.setdefault(s, (sign, it, None))
        out = {}
        for s in symbols:
            said = [own[s]] if s in own else [sector[g] for g, who in members.items() if s in who and g in sector]
            for sign, it, g in said:
                if sign < 0:
                    out[s] = {"title": it["title"], "date": it["published"][:10], "sector": g, "link": it.get("link")}
                    break
        return out

    # ------------------------------------------------------------ both together
    def _gather(self, symbols, sectors: dict[str, str], days: int = NEWS_DAYS) -> tuple[dict[str, list[dict]], dict[str, list[list[dict]]], dict[tuple, int]]:
        """(each stock's own filings and headlines, its groups' headlines that say which way they
        went, by group, and that way, by headline)."""
        want, members = set(symbols), group_members(sectors) if self.m.id == "IN" else {}
        oldest = (self.m.cal.now() - timedelta(days=days)).isoformat()
        got: dict[str, list[dict]] = {s: [] for s in symbols}
        says: dict[tuple, int] = {}
        for s, fs in (self.filings().get("items") or {}).items():
            if s in want:
                got[s] += [{"when": f["time"], "kind": "filing", "title": f"{f['subject']}: {f['text']}" if f["text"] and same(f["text"]) != same(f["subject"]) else f["subject"],
                            "link": f.get("link"), "source": "NSE filing"} for f in fs if f["time"] >= oldest]
        by_group: dict[str, list[dict]] = {}
        for it in self.recent():
            e = {"when": it["published"], "kind": "news", "title": it["title"], "link": it.get("link"), "source": it.get("source"), "sentiment": it.get("sentiment")}
            clear = tone(it, group=bool(it["groups"]))
            way = says[(e["when"], e["title"])] = clear or moved(it["title"]) or (0 if it["groups"] else view(it["title"]))
            for s in it.get("symbols") or []:
                if s in want and self._about(s, it, sectors):
                    got[s].append(e)
            if it["groups"] and way and not TIPS.search(it["title"]) and not PERIOD.search(PAPER.sub("", it["title"])):
                for g in it["groups"]:
                    by_group.setdefault(g, []).append({**e, "kind": "sector", "sector": g, "clear": bool(clear)})
        return got, {s: [by_group.get(g, []) for g, who in members.items() if s in who] for s in symbols}, says

    def events(self, symbols: list[str], sectors: dict[str, str], since: dict[str, str] | None = None, n: int = 4, days: int = NEWS_DAYS) -> dict[str, list[dict]]:
        """Per stock, newest first: filings, headlines about the company, clear ones about
        its sector. `since` limits each stock to what came on or after a date."""
        got, sector, _ = self._gather(symbols, sectors, days)
        out = {}
        for s in symbols:
            first = (since or {}).get(s)
            theirs = [e for es in sector[s] for e in [e for e in es if e["clear"] and not WRAP.search(e["title"])][:6]]
            xs = _once(e for e in got[s] + theirs if not first or e["when"][:10] >= first)
            if xs:
                # filings and sector news must not be crowded out by a stock with many headlines
                out[s] = xs[:n] if len(xs) <= n else sorted(_mix(xs, n), key=lambda e: e["when"], reverse=True)
        return out

    def group_day(self, group: str, before: str, day: str, way: int) -> bool:
        """Whether a stored headline says why a sector moved that way that day."""
        for it in self.recent():
            e = {"when": it["published"], "kind": "sector", "title": it["title"]}
            if group in it["groups"] and self._on(e, before, day):
                clear = tone(it, group=True) or moved(it["title"])
                if clear == way and self._explains(e, clear) >= 4 and not PERIOD.search(PAPER.sub("", it["title"])):
                    return True
        return False

    def on_big_days(self, big: dict[str, list[tuple[str, str, int]]], sectors: dict[str, str], n: int = 2, own: bool = False) -> dict[str, dict[str, list[dict]]]:
        """{stock: {day: what may explain that day's move}} for each stock's big days (followup.big_days):
        what names a cause first, and nothing that points the other way. With `own`, only what is
        about the company itself and says more than that the price moved."""
        got, sector, says = self._gather(list(big), sectors)
        out: dict[str, dict[str, list[dict]]] = {}
        for s, days in big.items():
            mine = got[s] + ([] if own else [e for es in sector[s] for e in es])
            for before, day, way in days:
                tones = {id(e): says.get((e["when"], e["title"]), 0) for e in mine}
                fits = [e for e in _once(e for e in mine if self._on(e, before, day)) if tones[id(e)] != -way
                        and (not own or happened(e["title"]) or e["kind"] != "filing" and self._explains(e, tones[id(e)]) >= 4)]
                if fits:
                    out.setdefault(s, {})[day] = sorted(fits, key=lambda e: (-self._explains(e, tones[id(e)]), not newsroom(e["title"], e["source"])))[:n]
        return out

    def _on(self, e: dict, before: str, day: str) -> bool:
        """Reported between the close of the session before and the end of that day. A report on the
        market counts from the day's open: the evening before, it is about that evening's close. So does
        any headline that says a price moved, in India, where nothing trades overnight. What a company
        files after the close moves the next session, not this one."""
        opens, closes, at, t = f"{self.m.cal.open:%H:%M}", f"{self.m.cal.close:%H:%M}", e["when"][:16], e["title"]
        if e["kind"] == "filing":
            return f"{before}T{closes}" < at <= f"{day}T{closes}"
        if WRAP.search(t) or self.m.id == "IN" and TRADED.search(PAPER.sub("", t)) and not ELSEWHERE.search(t):
            return f"{day}T{opens}" <= at and at[:10] <= day
        return f"{before}T{closes}" < at and at[:10] <= day

    @staticmethod
    def _explains(e: dict, way: int) -> int:
        """How much a report says about why: a cause before a mere move, the company's own news and
        its sector's before a market report that mentions the sector."""
        if e["kind"] == "filing":
            return 2
        if WRAP.search(e["title"]):
            return 0
        t = PAPER.sub("", e["title"])
        return (2 if way else 0) + (2 if way and says_why(e["title"], e["kind"] == "sector") else 0) + bool(DRIVER.search(t)) + (e["kind"] == "news")

    def why_market(self, it: dict, day: str, way: int) -> int | None:
        """How well a headline says why the whole market moved that way that day (7 is best), or None: 4 for
        naming a cause, 2 for a newsroom's, 1 for being written after the close, 2 less for one on the open."""
        at, t = it["published"][11:16], PAPER.sub("", it["title"])
        if it["published"][:10] != day or at < f"{self.m.cal.open:%H:%M}" or not MARKET[self.m.id].search(t) or GUESS.search(t) or not (DRIVER.search(t) or WHY.search(t)) or MILD.search(t) or PERIOD.search(t) or moved(t) != way:
            return None
        return 4 * bool(DRIVER.search(t)) + 2 * newsroom(it["title"], it.get("source")) + (at >= f"{self.m.cal.close:%H:%M}") - 2 * bool(OPENING.search(t))

    def market_days(self, days: list[tuple[str, str, int]]) -> dict[str, dict]:
        """{day: the headline that best says why the whole market moved that day}. One that names a
        cause goes first, then a newsroom's, then one written after the close; a forecast is not a reason."""
        out = {}
        for _, b, way in days:
            best = None
            for it in self.recent():  # newest first
                rank = self.why_market(it, b, way)
                if rank is not None and (best is None or rank > best[0] or rank == best[0] and rank % 2):  # of those after the close, the first
                    best = rank, {"when": it["published"], "kind": "market", "title": it["title"], "link": it.get("link"), "source": it.get("source")}
            if best:
                out[b] = best[1]
        return out


def same(title: str) -> str:
    """A headline without its paper, case and punctuation: agency stories run in several papers."""
    return re.sub(r"[^a-z0-9%]+", " ", PAPER.sub("", title).lower().replace("’s", "s").replace("'s", "s")).strip()


def _once(xs) -> list[dict]:
    """One story in several papers counts once; newest first."""
    told: dict = {}
    for e in xs:
        told.setdefault(same(e["title"]) if e["kind"] != "filing" else (e["when"], e["title"]), e)
    return sorted(told.values(), key=lambda e: e["when"], reverse=True)


def _mix(xs: list[dict], n: int) -> list[dict]:
    """The newest of each kind first, then the newest of the rest."""
    first = [next((e for e in xs if e["kind"] == k), None) for k in ("filing", "news", "sector")]
    picked = [e for e in first if e][:n]
    return picked + [e for e in xs if e not in picked][:n - len(picked)]
