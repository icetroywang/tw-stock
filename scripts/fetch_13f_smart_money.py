#!/usr/bin/env python3
"""Fetch US SEC EDGAR Form 13F-HR institutional holdings for Smart Money gurus.

Free, official, zero-API-key pipeline designed to run in GitHub Actions or locally.
Outputs data/aetf/smart_money_13f.json (schemaVersion: 1).

Usage:
  python scripts/fetch_13f_smart_money.py --out-dir data/aetf
  python scripts/fetch_13f_smart_money.py --self-test
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import re
import statistics
import sys
import time
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

import requests

SEC_USER_AGENT = os.environ.get(
    "SEC_USER_AGENT",
    "TWProWorkstation contact@twpro-research.org",
)
SEC_THROTTLE_SEC = 0.18
OPENFIGI_URL = "https://api.openfigi.com/v3/mapping"

GURUS: list[dict[str, str]] = [
    {"id": "berkshire", "name": "波克夏 (巴菲特)", "short": "波克夏", "monogram": "BH", "cik": "0001067983", "accent": "#1E3A5F"},
    {"id": "nvidia", "name": "輝達 NVIDIA", "short": "NVIDIA", "monogram": "NV", "cik": "0001045810", "accent": "#2E6F40"},
    {"id": "temasek", "name": "淡馬錫 Temasek", "short": "淡馬錫", "monogram": "TM", "cik": "0001021944", "accent": "#7A5B2A"},
    {"id": "hh", "name": "段永平 H&H", "short": "段永平", "monogram": "HH", "cik": "0001759760", "accent": "#8C3B3C"},
    {"id": "bridgewater", "name": "橋水基金", "short": "橋水", "monogram": "BW", "cik": "0001350694", "accent": "#34597E"},
    {"id": "duquesne", "name": "Druckenmiller", "short": "Duquesne", "monogram": "DQ", "cik": "0001536411", "accent": "#4A5A6A"},
    {"id": "gates", "name": "比爾蓋茲基金會", "short": "蓋茲基金", "monogram": "BG", "cik": "0001166559", "accent": "#2A6B6B"},
    {"id": "ark", "name": "木頭姐 ARK", "short": "ARK", "monogram": "AK", "cik": "0001697748", "accent": "#5A4B81"},
    {"id": "hhlr", "name": "高瓴資本 HHLR", "short": "高瓴HHLR", "monogram": "HL", "cik": "0001762304", "accent": "#7D4A3E"},
    {"id": "pershing", "name": "Bill Ackman", "short": "Pershing", "monogram": "PS", "cik": "0001336528", "accent": "#2C4C6B"},
]

# Curated CUSIP -> ticker map for high-frequency megacaps, ADRs, and guru holdings
CURATED_CUSIP_TICKER: dict[str, str] = {
    "037833100": "AAPL",
    "025816109": "AXP",
    "060505104": "BAC",
    "191216100": "KO",
    "166764100": "CVX",
    "674599105": "OXY",
    "615369105": "MCO",
    "500754106": "KHC",
    "H1467J104": "CB",
    "23804L103": "DVA",
    "92343E102": "VRSN",
    "023135106": "AMZN",
    "02079K305": "GOOGL",
    "02079K107": "GOOG",
    "594918104": "MSFT",
    "67066G104": "NVDA",
    "30303M102": "META",
    "88160R101": "TSLA",
    "11135F101": "AVGO",
    "874039100": "TSM",
    "007903107": "AMD",
    "64110L106": "NFLX",
    "70450Y103": "PYPL",
    "92826C839": "V",
    "57636Q104": "MA",
    "46625H100": "JPM",
    "084670702": "BRK.B",
    "084670108": "BRK.A",
    "949746101": "WFC",
    "172967424": "C",
    "68389X105": "ORCL",
    "22160K105": "COST",
    "931142103": "WMT",
    "437076102": "HD",
    "532457108": "LLY",
    "91324P102": "UNH",
    "478160104": "JNJ",
    "00287Y109": "ABBV",
    "742718109": "PG",
    "670100205": "NVO",
    "N07059210": "ASML",
    "G1151C101": "ACN",
    "458140100": "INTC",
    "747525103": "QCOM",
    "595112103": "MU",
    "038222105": "AMAT",
    "512807108": "LRCX",
    "482480100": "KLAC",
    "042068205": "ARM",
    "22266M104": "CRWV",
    "86800U104": "SMCI",
    "92345Y106": "VRT",
    "039653100": "AR",
    "69608A108": "PLTR",
    "18915M107": "NET",
    "22788C105": "CRWD",
    "697435105": "PANW",
    "82509L107": "SHOP",
    "19260Q107": "COIN",
    "770700102": "HOOD",
    "771049103": "RBLX",
    "77543R102": "ROKU",
    "88023U101": "TEM",
    "01609W102": "BABA",
    "722304102": "PDD",
    "47215P106": "JD",
    "056752108": "BIDU",
    "64115T104": "NTES",
    "90184L102": "TWTR",
    "149123101": "CAT",
    "244199105": "DE",
    "94106L109": "WM",
    "136375102": "CNI",
    "09247X101": "BLK",
    "78462F103": "SPY",
    "464287200": "IVV",
    "464287234": "EEM",
    "464287226": "AGG",
    "464287465": "EFA",
    "922908363": "VOO",
    "922042858": "VWO",
    "46090E103": "QQQ",
    "78463V107": "GLD",
    "79466L302": "CRM",
    "00724F101": "ADBE",
    "833445109": "SNOW",
    "23804L103": "DVA",
    "90353T100": "UBER",
    "009066101": "ABNB",
    "169656105": "CMG",
    "43300A203": "HLT",
    "76118Y104": "QSR",
    "115637209": "BF.B",
    "G8087W101": "SE",
    "04626A103": "AZN",
    "882508104": "TXN",
    "571748102": "MMC",
    "871829107": "SYY",
    "278642103": "EBAY",
    "194162103": "CL",
    "30231G102": "XOM",
    "00130H105": "AES",
    "464287432": "TLT",
    "464287457": "SHY",
    "110448107": "BTI",
    "620076307": "MSI",
    "G3223R108": "EVRG",
    "040413205": "ANET",
    "58733R102": "MELI",
    "G60754101": "MNST",
    "216648501": "COO",
    "550021109": "LULU",
    "88579Y101": "MMM",
    "369550108": "GD",
    "911312106": "UPS",
    "31428X106": "FDX",
    "855244109": "SBUX",
    "654106103": "NKE",
    "012653101": "ALB",
    "20030N101": "CMCSA",
    "254687106": "DIS",
    "81762P102": "NOW",
    "46120E602": "ISRG",
    "872590104": "TMUS",
    "92343V104": "VZ",
    "00206R102": "T",
    "11133T103": "BR",
    "097023105": "BA",
    "252131107": "DXCM",
    "125523100": "CI",
    "375558103": "GILD",
    "92532F100": "VRTX",
    "679580100": "ODFL",
    "126408103": "CSX",
    "907818108": "UNP",
    "81369Y605": "XLF",
    "81369Y803": "XLK",
    "81369Y209": "XLV",
    "302491303": "FMC",
    "G47791101": "IGT",
    "87166B102": "SYMC",
    "219350105": "GLW",
    "744320102": "PRU",
    "032654105": "ADI",
    "62944T105": "NVR",
    "526057104": "LEN",
    "02376R102": "AAL",
    "247361702": "DAL",
    "910047109": "UAL",
    "418056107": "HAS",
    "235851102": "DHR",
    "883556102": "TMO",
    "03027X100": "AMT",
    "17275R102": "CSCO",
    "459200101": "IBM",
    "053015103": "ADP",
    "03743Q108": "APA",
    "65339F101": "NEE",
    "G30397106": "ENPH",
    "29444U700": "EQIX",
    "26875P101": "EOG",
    "670346105": "NUE",
    "172062101": "CINF",
    "617446448": "MS",
    "38141G104": "GS",
    "02209S103": "MO",
    "718172109": "PM",
    "001055102": "AFL",
    "40434L105": "HPQ",
    "24703L202": "DELL",
    "75886F107": "REGN",
    "12572Q105": "CME",
    "45866F104": "ICE",
    "808513105": "SCHW",
    "126650100": "CVS",
    "020002101": "ALL",
    "74144T108": "TROW",
    "98419M100": "XYL",
    "34354P105": "FLR",
    "11282X103": "BN",
    "336433107": "FSLR",
    "053484101": "AVB",
    "756109104": "O",
    "713448108": "PEP",
    "882508104": "TXN",
    "023608102": "AEE",
    "404280406": "HSBC",
    "780259305": "SHEL",
    "98978V103": "ZTS",
    "852234103": "SQ",
    "88339J105": "TTD",
    "701094104": "PH",
    "857477103": "STT",
    "064058100": "BK",
    "655844108": "NSC",
    "053611109": "AVY",
    "09260D107": "BX",
    "002824100": "ABT",
    "099724106": "BWA",
    "749685103": "RPM",
    "461202103": "INTU",
    "05508R106": "BGM",
    "337932107": "FE",
    "64125C109": "NBIS",
    "G8232Y101": "SNDK",
    "G6683N103": "NU",
    "04351G101": "ASND",
    "562750109": "MANH",
    "929740108": "WAB",
    "91307C102": "UTHR",
    "37940X102": "GPN",
    "11120U105": "BRX",
    "880345103": "TNC",
    "494368103": "KMB",
    "58933Y105": "MRK",
    "717081103": "PFE",
    "09062X103": "BIIB",
    "031162100": "AMGN",
    "443201108": "HWM",
    "036752103": "ELV",
    "452308109": "ITW",
    "98956P102": "ZBH",
    "007973100": "AEM",
    "11271J107": "BN",
    "885215566": "TF",
    "G54950103": "LIN",
    "256677105": "DG",
    "256746108": "DLTR",
    "45337C102": "INCY",
    "693506107": "PPG",
    "302492102": "FMC",
    "009158106": "APD",
    "G87052109": "STX",
    "958102105": "WDC",
    "042735100": "ARW",
    "42824C109": "HPE",
    "001084102": "AGCO",
    "101137107": "BSX",
    "89151E109": "TTE",
    "217204106": "CPRT",
    "151020104": "CELG",
    "80105N105": "SNY",
    "64118B100": "NBIX",
    "98138H101": "WDAY",
    "501889208": "LKQ",
    "427866108": "HSY",
    "573284106": "MLM",
    "384802104": "GWW",
    "446150104": "HBAN",
    "693475105": "PNC",
    "902973304": "USB",
    "42250P103": "WELL",
    "609207105": "MDLZ",
    "21036P108": "STZ",
    "517834107": "LVS",
    "983134107": "WYNN",
    "552953101": "MGM",
    "G29183103": "ETN",
    "49456B101": "KMI",
    "69351T106": "PPL",
    "87165B103": "SYF",
    "14040H105": "COF",
    "254709108": "DFS",
    "904767704": "UL",
    "444859102": "HUM",
    "125896100": "CMS",
    "23331A109": "DHI",
    "89417E109": "TRV",
    "74340W103": "PLD",
    "832696405": "SJM",
    "501044101": "KR",
    "539830109": "LMT",
    "75513E101": "RTX",
    "666807102": "NOC",
    "369604301": "GE",
    "438516106": "HON",
    "00846U101": "A",
    "989207105": "ZBRA",
    "260557103": "DOW",
    "26614N102": "DD",
    "00507V109": "ATVI",
    "285512109": "EA",
    "874054109": "TTWO",
    "91913Y100": "VLO",
    "56585A102": "MPC",
    "718546104": "PSX",
    "20825C104": "COP",
    "806857108": "SLB",
    "406216101": "HAL",
    "05722G100": "BKR",
    "695156109": "PKG",
    "460146103": "IP",
    "87612E106": "TGT",
    "548661107": "LOW",
    "872540109": "TJX",
    "778296103": "ROST",
    "571903202": "MAR",
    "29786A106": "ETSY",
    "98421M106": "XRX",
    "303250104": "FICO",
    "595017104": "MCHP",
    "67066G104": "NVDA",
    "743315103": "PGR",
    "37045V100": "GM",
    "345370860": "F",
    "776696106": "ROP",
    "256163106": "DOCU",
    "98980L101": "ZM",
    "68902V107": "OTIS",
    "14448C104": "CARR",
    "099502106": "BAH",
    "525327102": "LDOS",
    "023135106": "AMZN",
    "594918104": "MSFT",
    "78409V104": "SPGI",
    "902494103": "TSN",
    "44107P104": "HST",
    "922475108": "VEEV",
    "29476L107": "EQR",
    "867914103": "TFC",
    "31620M106": "FIS",
    "337738108": "FI",
    "053332102": "AZO",
    "67103H107": "ORLY",
    "156700106": "LUMN",
    "531229755": "FWONK",
    "828806109": "SPG",
    "48251W104": "KKR",
    "037833100": "AAPL",
    "88160R101": "TSLA",
    "025816109": "AXP",
    "171779309": "CIEN",
    "81181C104": "SEZL",
    "12008R107": "BLDR",
    "G4412G101": "HDB",
    "466313103": "JBL",
    "33829M101": "FIVE",
    "45384B106": "INSP",
    "731572103": "PII",
    "00165C302": "AMC",
    "74762E102": "PWR",
    "25470F104": "WBD",
    "25470F302": "WBD",
    "693718108": "PCAR",
    "629377508": "NRG",
    "927804104": "VRT",
    "12503M108": "CBOE",
    "918204108": "VFC",
    "60855R100": "MOH",
    "15135B101": "CNC",
    "302130109": "EXPD",
    "12541W209": "CHRW",
    "233331107": "DTE",
    "983919101": "XLNX",
    "G98239109": "XP",
    "G84720104": "STNE",
    "05550J101": "BSY",
    "90138F102": "TWLO",
    "23804L103": "DVA",
    "49446R109": "KIM",
    "008252108": "AMG",
    "018802108": "LNT",
    "032095101": "APH",
    "626717102": "MUSA",
    "751212101": "RL",
    "83406F102": "SOFI",
    "64110D104": "NTAP",
    "74834L100": "DGX",
    "50540R409": "LH",
    "278865100": "ECL",
    "92343X100": "VRSK",
    "237194105": "DRI",
    "988498101": "YUM",
    "580135101": "MCD",
    "26884L109": "EQT",
    "16411R208": "LNG",
    "165167735": "CHK",
    "690742101": "OC",
    "36162J106": "GEO",
    "001055102": "AFL",
    "824348106": "SHW",
    "29472R108": "ELS",
    "40412C101": "HCA",
    "654902204": "NOK",
    "294821608": "ERIC",
    "231021106": "CMI",
    "637071101": "NOV",
    "431571108": "HI",
    "049468101": "TEAM",
    "25809K105": "DASH",
    "02665T306": "AMRN",
    "G81276100": "SGEN",
    "71943U104": "PHYS",
    "928563402": "VMW",
    "G25508105": "CRH",
    "G25839104": "DLO",
    "04316A108": "ARTNA",
    "88688T100": "TME",
    "090043100": "BILI",
    "53227W101": "LI",
    "62914V106": "NIO",
    "98422D105": "XPEV",
    "36164V800": "FUTU",
    "G0750C108": "BGNE",
    "071734107": "BHC",
    "984241109": "YMM",
    "48123V102": "BZ",
    "88032Q109": "TCEHY",
    "482834105": "KE",
    "G1151C101": "ACN",
    "871607107": "SNPS",
    "127387108": "CDNS",
    "57667L107": "MTCH",
    "09609G100": "BMA",
    "G7997R103": "STX",
    "00773T101": "AER",
    "11135F101": "AVGO",
    "88642R109": "TDG",
    "749717104": "RRC",
    "773903109": "ROK",
    "015271109": "ARE",
    "922417100": "VECO",
    "29250N105": "ENB",
    "87161C501": "SYK",
    "863667101": "SYK",
    "600544100": "MLKN",
    "879369106": "TFX",
    "032511107": "AEP",
    "82481R106": "SHG",
    "693656100": "PVH",
    "68622V106": "ONTO",
    "14040H105": "COF",
    "75102W103": "RLX",
    "G9618E107": "WTM",
    "527288104": "LUK",
    "64115A204": "NMR",
    "22822V101": "CCI",
    "82669G104": "SBNY",
    "929160109": "VMC",
    "67059N108": "NTNX",
    "87918A105": "TDOC",
    "69553P100": "PATH",
    "91332U101": "U",
    "071813109": "BAX",
    "294752100": "EQC",
    "03076C106": "AMP",
    "00912X302": "AL",
    "G5876H105": "MRVL",
    "573874104": "MRVL",
    "46187W107": "INVH",
    "253868103": "DLR",
    "989701107": "ZION",
    "58502B106": "MD",
    "749660106": "R",
    "G02602103": "DOX",
    "09656G106": "BMO",
    "866674104": "SUI",
    "00164V103": "AMC",
    "92556V106": "VTRS",
    "037833100": "AAPL",
    "98850P109": "YUMC",
    "40171V100": "G",
    "228368106": "CCK",
    "518439104": "EL",
    "40414L109": "DOC",
    "714046109": "PKI",
    "681919106": "OMC",
    "311900104": "FAST",
    "018581108": "BFH",
    "02376R102": "AAL",
    "05946K101": "BBVA",
    "030420103": "AWK",
    "655664100": "NDSN",
    "03073E105": "COR",
    "031100100": "AME",
    "025932104": "AFG",
    "842587107": "SO",
    "26441C204": "DUK",
    "25746U109": "D",
    "09260D107": "BX",
    "001055102": "AFL",
    "032654105": "ADI",
    "744573106": "PEG",
    "30040W108": "ES",
    "969457100": "WMB",
    "G4918T108": "IVZ",
    "00130H105": "AES",
    "824348106": "SHW",
    "04685W103": "ATAI",
    "25461T100": "CRDO",
    "891894107": "TRUP",
    "88362T103": "TEM",
    "90384S303": "ULTA",
    "23332B106": "RXRX",
    "G0250X107": "AMCR",
    "78410G104": "SBAC",
    "040413106": "ANET",
    "461202103": "INTU",
    "22160N109": "CSGP",
    "42809H107": "HES",
    "670002401": "NVMI",
    "G3643J108": "FLUT",
    "69331C108": "PCG",
    "313855108": "F",
    "844741108": "LUV",
    "87157D109": "SMG",
    "45168D104": "IDXX",
    "592688105": "MTD",
    "934423104": "WBD",
    "03662Q105": "ANSS",
    "00971T101": "AKAM",
    "315616102": "FFIV",
    "37959E102": "GL",
    "297178105": "ESS",
    "29364G103": "ETR",
    "26817Q886": "DX",
    "74460D109": "PSA",
    "962166104": "WY",
    "464287184": "FXI",
    "464287655": "IWM",
    "464287499": "IWR",
    "464287192": "EWZ",
    "464286848": "EWJ",
    "464287804": "IJR",
    "922042874": "VGK",
    "464287598": "IWD",
    "464287614": "IWF",
    "464287648": "IWO",
    "464287630": "IWN",
    "464287507": "IJH",
    "921937835": "BND",
    "922908769": "VTI",
    "78464A607": "SPLV",
    "464288513": "HYG",
    "464287242": "LQD",
    "921943858": "VEA",
    "92206C870": "VCIT",
    "464288588": "MBB",
    "464288612": "TIP",
    "78468R663": "BIL",
    "464287440": "IEF",
    "464287176": "TIP",
    "78464A755": "XBI",
    "81369Y407": "XLY",
    "81369Y506": "XLE",
    "81369Y308": "XLP",
    "81369Y704": "XLI",
    "81369Y100": "XLB",
    "81369Y886": "XLU",
    "81369Y860": "XLRE",
    "81369Y852": "XLC",
    "78462F103": "SPY",
    "464286103": "EWA",
    "464286731": "EWT",
    "464286772": "EWY",
    "464286608": "EWG",
    "464286871": "EWH",
    "464286673": "EWS",
    "464286707": "EWU",
    "464286509": "EWC",
    "464286806": "EWP",
    "464286665": "INDA",
    "464286582": "EWW",
    "02079K305": "GOOGL",
    "02079K107": "GOOG",
    "654106103": "NKE",
    "91324P102": "UNH",
    "437076102": "HD",
    "532457108": "LLY",
    "001055102": "AFL",
    "171340102": "CHD",
    "431475102": "HEI.A",
    "422806208": "HEI.A",
    "004225108": "ABCL",
    "46266C105": "IQV",
    "025537101": "AEP",
    "G4412G101": "HDB",
    "052800109": "ALV",
    "64110L106": "NFLX",
    "G96629103": "WRB",
    "744320102": "PRU",
    "256677105": "DG",
    "007903107": "AMD",
    "92826C839": "V",
    "57636Q104": "MA",
    "83088M102": "SWKS",
    "747525103": "QCOM",
    "550241103": "LITE",
    "19247G107": "COHR",
    "45845P108": "IRDM",
    "891092108": "TTC",
    "700517105": "PII",
    "02005N100": "ALLY",
    "459506101": "IFF",
    "651639106": "NEM",
    "067901108": "GOLD",
    "032170109": "AMR",
    "099724106": "BWA",
    "929160109": "VMC",
    "260003108": "DOV",
    "018581108": "BFH",
    "585055106": "MDT",
    "58463J304": "MPW",
    "718172109": "PM",
    "02209S103": "MO",
    "443510607": "HUBB",
    "887389104": "TKR",
    "883556102": "TMO",
    "00287Y109": "ABBV",
    "737630103": "POOL",
    "518439104": "EL",
    "78486Q101": "SIVB",
    "913903100": "UHS",
    "20030N101": "CMCSA",
    "87166B102": "GEN",
    "682680103": "OKE",
    "G1151C101": "ACN",
    "11135F101": "AVGO",
    "874039100": "TSM",
    "00090Q103": "ADT",
    "015351109": "ALXN",
    "042735100": "ARW",
    "G3223R108": "EVRG",
    "22160K105": "COST",
    "931142103": "WMT",
    "594918104": "MSFT",
    "023135106": "AMZN",
    "30303M102": "META",
    "02079K305": "GOOGL",
    "02079K107": "GOOG",
    "67066G104": "NVDA",
    "G98239109": "XP",
    "042068205": "ARM",
    "22266M104": "CRWV",
    "64125C109": "NBIS",
    "G8232Y101": "SNDK",
    "237266101": "DAR",
    "969904101": "WSM",
    "G5876H105": "MRVL",
    "25461T100": "CRDO",
    "458140100": "INTC",
    "88160R101": "TSLA",
    "770700102": "HOOD",
    "19260Q107": "COIN",
    "69608A108": "PLTR",
    "22788C105": "CRWD",
    "18915M107": "NET",
    "697435105": "PANW",
    "82509L107": "SHOP",
    "056752108": "BIDU",
    "01609W102": "BABA",
    "722304102": "PDD",
    "47215P106": "JD",
    "464286731": "EWT",
}

NAME_TICKER_HINTS: list[tuple[str, str]] = [
    ("TAIWAN SEMICONDUCTOR", "TSM"),
    ("NVIDIA CORP", "NVDA"),
    ("APPLE INC", "AAPL"),
    ("MICROSOFT CORP", "MSFT"),
    ("AMAZON COM", "AMZN"),
    ("ALPHABET INC", "GOOGL"),
    ("META PLATFORMS", "META"),
    ("BROADCOM INC", "AVGO"),
    ("TESLA INC", "TSLA"),
    ("BERKSHIRE HATHAWAY", "BRK.B"),
    ("BANK OF AMERICA", "BAC"),
    ("AMERICAN EXPRESS", "AXP"),
    ("COCA COLA", "KO"),
    ("CHEVRON CORP", "CVX"),
    ("OCCIDENTAL PETE", "OXY"),
    ("MOODYS CORP", "MCO"),
    ("KRAFT HEINZ", "KHC"),
    ("VERISIGN", "VRSN"),
    ("CHUBB LIMITED", "CB"),
    ("DAVITA INC", "DVA"),
    ("ARM HOLDINGS", "ARM"),
    ("COREWEAVE", "CRWV"),
    ("INTEL CORP", "INTC"),
    ("APPLIED DIGITAL", "APLD"),
    ("NEBIUS GROUP", "NBIS"),
    ("SANDISK", "SNDK"),
    ("PDD HOLDINGS", "PDD"),
    ("ALIBABA GROUP", "BABA"),
    ("PINDUODUO", "PDD"),
    ("BAIDU INC", "BIDU"),
    ("NETEASE", "NTES"),
    ("COSTCO WHSL", "COST"),
    ("HOME DEPOT", "HD"),
    ("WALMART INC", "WMT"),
    ("PALANTIR", "PLTR"),
    ("SHOPIFY", "SHOP"),
    ("COINBASE", "COIN"),
    ("ROBINHOOD", "HOOD"),
    ("CLOUDFLARE", "NET"),
    ("CROWDSTRIKE", "CRWD"),
    ("ASML HOLDING", "ASML"),
    ("ELI LILLY", "LLY"),
    ("NOVO-NORDISK", "NVO"),
    ("BLACKROCK", "BLK"),
    ("MASTERCARD", "MA"),
    ("VISA INC", "V"),
    ("JPMORGAN", "JPM"),
    ("ORACLE CORP", "ORCL"),
    ("NETFLIX INC", "NFLX"),
    ("ADVANCED MICRO", "AMD"),
    ("MICRON TECH", "MU"),
    ("APPLIED MATLS", "AMAT"),
    ("LAM RESEARCH", "LRCX"),
    ("KLA CORP", "KLAC"),
    ("QUALCOMM", "QCOM"),
    ("CATERPILLAR", "CAT"),
    ("DEERE & CO", "DE"),
    ("WASTE MGMT", "WM"),
    ("CANADIAN NATL", "CNI"),
    ("HILTON WORLDWIDE", "HLT"),
    ("CHIPOTLE", "CMG"),
    ("RESTAURANT BRANDS", "QSR"),
    ("UBER TECHNOLOGIES", "UBER"),
    ("BROOKFIELD CORP", "BN"),
    ("SPDR S&P 500", "SPY"),
    ("ISHARES CORE S&P", "IVV"),
    ("INVESCO QQQ", "QQQ"),
    ("VANGUARD", "VOO"),
    ("MERCADOLIBRE", "MELI"),
    ("VERTIV HOLDINGS", "VRT"),
    ("TEMPUS AI", "TEM"),
    ("ROKU INC", "ROKU"),
    ("ROBLOX", "RBLX"),
    ("CRISPR THERAPEUTICS", "CRSP"),
    ("SEA LTD", "SE"),
]

DONUT_PALETTE = [
    "#1E3A5F",
    "#3B6C96",
    "#6B8FB0",
    "#9A6B16",
    "#0F7A65",
    "#C63637",
    "#A8B0BC",
]


def _local_tag(tag: str) -> str:
    return tag.rsplit("}", 1)[-1] if "}" in tag else tag


def _clean_text(el: ET.Element | None) -> str:
    if el is None or el.text is None:
        return ""
    return re.sub(r"\s+", " ", el.text).strip()


def _parse_num(raw: str) -> float:
    cleaned = re.sub(r"[^0-9.\-]", "", raw or "")
    if not cleaned:
        return 0.0
    try:
        return float(cleaned)
    except ValueError:
        return 0.0


def infer_ticker_from_name(name: str, cusip: str) -> str:
    cusip_u = (cusip or "").strip().upper()
    if cusip_u in CURATED_CUSIP_TICKER:
        return CURATED_CUSIP_TICKER[cusip_u]
    name_u = (name or "").upper()
    for needle, tkr in NAME_TICKER_HINTS:
        if needle in name_u:
            return tkr
    return ""


def parse_infotable_xml(xml_text: str) -> list[dict[str, Any]]:
    """Parse SEC 13F infotable XML into normalized aggregated equity holdings."""
    root = ET.fromstring(xml_text)
    raw_rows: list[dict[str, Any]] = []

    for node in root.iter():
        if _local_tag(node.tag).lower() != "infotable":
            continue
        fields: dict[str, str] = {}
        put_call = ""
        shares_val = 0.0
        shares_type = ""
        for child in node:
            ctag = _local_tag(child.tag).lower()
            if ctag == "putcall":
                put_call = _clean_text(child).upper()
            elif ctag == "shrsorprnamt":
                for sub in child:
                    stag = _local_tag(sub.tag).lower()
                    if stag == "sshprnamt":
                        shares_val = _parse_num(_clean_text(sub))
                    elif stag == "sshprnamttype":
                        shares_type = _clean_text(sub).upper()
            else:
                fields[ctag] = _clean_text(child)

        # Skip options (PUT/CALL) and bonds/principal amounts
        if put_call in ("PUT", "CALL"):
            continue
        if shares_type == "PRN":
            continue
        cusip = fields.get("cusip", "").upper().strip()
        val_raw = _parse_num(fields.get("value", "0"))
        if not cusip or (val_raw <= 0 and shares_val <= 0):
            continue
        raw_rows.append({
            "cusip": cusip,
            "name": fields.get("nameofissuer", "").strip() or cusip,
            "value_raw": val_raw,
            "shares": shares_val,
        })

    if not raw_rows:
        return []

    # Auto-detect value units: since Q1 2023 SEC requires exact USD (not $thousands).
    # If median(value_raw / shares) < 1.5, the filing is reported in thousands of USD.
    ratios = [
        r["value_raw"] / r["shares"]
        for r in raw_rows
        if r["shares"] > 0 and r["value_raw"] > 0
    ]
    is_thousands = bool(ratios and statistics.median(ratios) < 1.5)
    scale = 1000.0 if is_thousands else 1.0

    # Aggregate duplicate CUSIP entries (different investment managers inside same filing)
    agg: dict[str, dict[str, Any]] = {}
    for r in raw_rows:
        c = r["cusip"]
        val_usd = r["value_raw"] * scale
        if c not in agg:
            agg[c] = {"cusip": c, "name": r["name"], "valueUsd": val_usd, "shares": r["shares"]}
        else:
            agg[c]["valueUsd"] += val_usd
            agg[c]["shares"] += r["shares"]
            if len(r["name"]) < len(agg[c]["name"]) and len(r["name"]) >= 2:
                agg[c]["name"] = r["name"]

    out = list(agg.values())
    out.sort(key=lambda x: x["valueUsd"], reverse=True)
    return out


def select_latest_two_13f_filings(submissions: dict[str, Any]) -> list[dict[str, str]]:
    """Return latest 2 distinct reportDate 13F-HR(/A) filings (amendment supersedes original)."""
    recent = submissions.get("filings", {}).get("recent", {})
    forms = recent.get("form", [])
    dates = recent.get("filingDate", [])
    report_dates = recent.get("reportDate", [])
    accessions = recent.get("accessionNumber", [])

    by_report: dict[str, dict[str, str]] = {}
    for form, fdate, rdate, acc in zip(forms, dates, report_dates, accessions):
        if form not in ("13F-HR", "13F-HR/A"):
            continue
        if not rdate or not acc:
            continue
        existing = by_report.get(rdate)
        if existing is None:
            by_report[rdate] = {"form": form, "filingDate": fdate, "reportDate": rdate, "accession": acc}
        else:
            # Prefer newer filingDate, or amendment on same date
            if (fdate > existing["filingDate"]) or (fdate == existing["filingDate"] and form.endswith("/A")):
                by_report[rdate] = {"form": form, "filingDate": fdate, "reportDate": rdate, "accession": acc}

    ordered = sorted(by_report.values(), key=lambda x: x["reportDate"], reverse=True)
    return ordered[:2]


def compute_holdings_diff(
    cur_rows: list[dict[str, Any]],
    prev_rows: list[dict[str, Any]] | None,
    cusip_map: dict[str, str],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]], float]:
    """Compute topHoldings (top 30 + notable clears), topMoves (4), donutSlices (7), totalValueUsdB."""
    total_usd = sum(r["valueUsd"] for r in cur_rows)
    total_b = round(total_usd / 1e9, 2)
    prev_by_cusip = {r["cusip"]: r for r in (prev_rows or [])}
    cur_by_cusip = {r["cusip"]: r for r in cur_rows}

    def resolve_tkr(cusip: str, name: str) -> str:
        t = cusip_map.get(cusip) or infer_ticker_from_name(name, cusip)
        return t or cusip[:6]

    all_cur: list[dict[str, Any]] = []
    for r in cur_rows:
        c = r["cusip"]
        val_m = round(r["valueUsd"] / 1e6, 2)
        wt = round((r["valueUsd"] / total_usd) * 100.0, 2) if total_usd > 0 else 0.0
        pr = prev_by_cusip.get(c)
        prev_sh = pr["shares"] if pr else 0.0
        prev_val_m = round(pr["valueUsd"] / 1e6, 2) if pr else 0.0
        diff_sh = r["shares"] - prev_sh
        diff_val_m = round(val_m - prev_val_m, 2)
        if prev_rows is None:
            action = "hold"
            chg_pct = None
        elif pr is None:
            action = "new"
            chg_pct = None
        elif prev_sh > 0:
            chg_pct = round((diff_sh / prev_sh) * 100.0, 2)
            if abs(chg_pct) < 0.5:
                action = "hold"
            elif diff_sh > 0:
                action = "add"
            else:
                action = "reduce"
        else:
            action = "hold"
            chg_pct = None

        all_cur.append({
            "ticker": resolve_tkr(c, r["name"]),
            "name": _pretty_issuer(r["name"]),
            "cusip": c,
            "weightPct": wt,
            "valueUsdM": val_m,
            "shares": int(round(r["shares"])),
            "prevShares": int(round(prev_sh)) if prev_rows is not None else None,
            "diffShares": int(round(diff_sh)) if prev_rows is not None else 0,
            "diffValueUsdM": diff_val_m if prev_rows is not None else 0.0,
            "sharesChgPct": chg_pct,
            "action": action,
        })

    cleared: list[dict[str, Any]] = []
    if prev_rows is not None:
        for c, pr in prev_by_cusip.items():
            if c not in cur_by_cusip and pr["valueUsd"] >= 5e6:
                pm = round(pr["valueUsd"] / 1e6, 2)
                cleared.append({
                    "ticker": resolve_tkr(c, pr["name"]),
                    "name": _pretty_issuer(pr["name"]),
                    "cusip": c,
                    "weightPct": 0.0,
                    "valueUsdM": 0.0,
                    "shares": 0,
                    "prevShares": int(round(pr["shares"])),
                    "diffShares": -int(round(pr["shares"])),
                    "diffValueUsdM": -pm,
                    "sharesChgPct": -100.0,
                    "action": "clear",
                })
        cleared.sort(key=lambda x: x["diffValueUsdM"])

    # Build topHoldings: top 30 current + up to 6 biggest cleared positions
    top_holdings = all_cur[:30] + cleared[:6]

    # Build topMoves: biggest absolute USD changes across non-hold rows
    movers = [h for h in (all_cur + cleared) if h["action"] != "hold" and abs(h["diffValueUsdM"]) > 0.01]
    movers.sort(key=lambda x: abs(x["diffValueUsdM"]), reverse=True)
    top_moves = [
        {
            "ticker": m["ticker"],
            "name": m["name"],
            "action": m["action"],
            "diffValueUsdM": m["diffValueUsdM"],
            "sharesChgPct": m["sharesChgPct"],
        }
        for m in movers[:4]
    ]

    # Donut slices: top 6 + "其他"
    donut: list[dict[str, Any]] = []
    top6 = all_cur[:6]
    used_wt = 0.0
    for idx, h in enumerate(top6):
        donut.append({
            "label": h["ticker"],
            "weightPct": h["weightPct"],
            "color": DONUT_PALETTE[idx % len(DONUT_PALETTE)],
        })
        used_wt += h["weightPct"]
    other_wt = round(max(0.0, 100.0 - used_wt), 2)
    if other_wt >= 0.5:
        donut.append({"label": "其他", "weightPct": other_wt, "color": DONUT_PALETTE[-1]})

    return top_holdings, top_moves, donut, total_b


def _pretty_issuer(name: str) -> str:
    n = re.sub(r"\s+", " ", (name or "")).strip()
    if len(n) <= 28:
        return n.title() if n.isupper() else n
    return (n[:27].title() if n.isupper() else n[:27]) + "…"


def resolve_cusips_openfigi(session: requests.Session, cusips: list[str]) -> dict[str, str]:
    """Batch-resolve unknown CUSIPs via free unauthenticated OpenFIGI API (best effort)."""
    unknown = [c for c in dict.fromkeys(cusips) if c and c not in CURATED_CUSIP_TICKER]
    resolved: dict[str, str] = {}
    if not unknown:
        return resolved
    # OpenFIGI unauthenticated limit allows up to 10 jobs per request
    for i in range(0, min(len(unknown), 60), 10):
        chunk = unknown[i : i + 10]
        payload = [{"idType": "ID_CUSIP", "idValue": c, "exchCode": "US"} for c in chunk]
        try:
            r = session.post(OPENFIGI_URL, json=payload, timeout=12)
            if r.status_code != 200:
                break
            data = r.json()
            for cusip, item in zip(chunk, data):
                hits = item.get("data") if isinstance(item, dict) else None
                if hits and hits[0].get("ticker"):
                    tkr = str(hits[0]["ticker"]).strip().upper()
                    if re.match(r"^[A-Z]{1,6}([.\-][A-Z]{1,2})?$", tkr):
                        resolved[cusip] = tkr
            time.sleep(0.35)
        except Exception:
            break
    return resolved


def fetch_infotable_xml(session: requests.Session, cik10: str, accession: str) -> str | None:
    cik_num = str(int(cik10))
    acc_nodash = accession.replace("-", "")
    base_url = f"https://www.sec.gov/Archives/edgar/data/{cik_num}/{acc_nodash}"
    idx_url = f"{base_url}/index.json"
    r = session.get(idx_url, timeout=20)
    time.sleep(SEC_THROTTLE_SEC)
    if r.status_code != 200:
        return None
    items = r.json().get("directory", {}).get("item", [])
    xml_candidates = [it.get("name", "") for it in items if str(it.get("name", "")).lower().endswith(".xml")]
    # Exclude primary_doc.xml (cover page) — pick infotable xml or largest non-primary xml
    info_xml = None
    for name in xml_candidates:
        nl = name.lower()
        if nl == "primary_doc.xml":
            continue
        if "infotable" in nl or "information" in nl or "form13f" in nl:
            info_xml = name
            break
    if not info_xml:
        others = [n for n in xml_candidates if n.lower() != "primary_doc.xml"]
        if not others:
            return None
        info_xml = sorted(
            others,
            key=lambda n: next((int(it.get("size") or 0) for it in items if it.get("name") == n), 0),
            reverse=True,
        )[0]
    xr = session.get(f"{base_url}/{info_xml}", timeout=25)
    time.sleep(SEC_THROTTLE_SEC)
    if xr.status_code != 200:
        return None
    return xr.text


def fetch_all_gurus() -> dict[str, Any]:
    session = requests.Session()
    session.headers.update({"User-Agent": SEC_USER_AGENT, "Accept-Encoding": "gzip, deflate"})

    raw_results: list[tuple[dict[str, str], list[dict[str, str]], list[dict[str, Any]], list[dict[str, Any]] | None]] = []
    unknown_cusips: list[str] = []

    for g in GURUS:
        cik10 = g["cik"]
        try:
            sub_url = f"https://data.sec.gov/submissions/CIK{cik10}.json"
            r = session.get(sub_url, timeout=20)
            time.sleep(SEC_THROTTLE_SEC)
            if r.status_code != 200:
                print(f"[WARN] {g['short']} ({cik10}): HTTP {r.status_code}")
                continue
            filings = select_latest_two_13f_filings(r.json())
            if not filings:
                print(f"[WARN] {g['short']}: no 13F-HR filings found")
                continue

            cur_xml = fetch_infotable_xml(session, cik10, filings[0]["accession"])
            if not cur_xml:
                print(f"[WARN] {g['short']}: infotable XML missing for {filings[0]['reportDate']}")
                continue
            cur_rows = parse_infotable_xml(cur_xml)
            if not cur_rows:
                print(f"[WARN] {g['short']}: empty equity rows for {filings[0]['reportDate']}")
                continue

            prev_rows = None
            if len(filings) >= 2:
                prev_xml = fetch_infotable_xml(session, cik10, filings[1]["accession"])
                if prev_xml:
                    prev_rows = parse_infotable_xml(prev_xml)

            for row in cur_rows[:25]:
                if not infer_ticker_from_name(row["name"], row["cusip"]):
                    unknown_cusips.append(row["cusip"])

            raw_results.append((g, filings, cur_rows, prev_rows))
            print(f"[OK] {g['short']}: {filings[0]['reportDate']} ({len(cur_rows)} holdings)")
        except Exception as exc:
            print(f"[ERR] {g['short']}: {exc}")

    # Best-effort OpenFIGI batch lookup for unknown top CUSIPs
    cusip_map = dict(CURATED_CUSIP_TICKER)
    try:
        figi_hits = resolve_cusips_openfigi(session, unknown_cusips)
        if figi_hits:
            cusip_map.update(figi_hits)
            print(f"[INFO] OpenFIGI resolved {len(figi_hits)} extra tickers")
    except Exception:
        pass

    gurus_out: list[dict[str, Any]] = []
    for g, filings, cur_rows, prev_rows in raw_results:
        top_h, top_m, donut, total_b = compute_holdings_diff(cur_rows, prev_rows, cusip_map)
        gurus_out.append({
            "id": g["id"],
            "name": g["name"],
            "short": g["short"],
            "monogram": g["monogram"],
            "cik": g["cik"],
            "accent": g["accent"],
            "reportDate": filings[0]["reportDate"],
            "filingDate": filings[0]["filingDate"],
            "prevReportDate": filings[1]["reportDate"] if len(filings) >= 2 else None,
            "totalValueUsdB": total_b,
            "holdingCount": len(cur_rows),
            "topHoldings": top_h,
            "topMoves": top_m,
            "donutSlices": donut,
        })

    tz_tw = dt.timezone(dt.timedelta(hours=8))
    return {
        "schemaVersion": 1,
        "generatedAt": dt.datetime.now(tz_tw).isoformat(timespec="seconds"),
        "source": "sec-edgar",
        "isDemo": False,
        "gurus": gurus_out,
    }


def run_self_test() -> None:
    # Test 1: Namespace-agnostic XML + option exclusion + duplicate CUSIP aggregation + exact USD
    sample_xml_usd = """<?xml version="1.0" encoding="UTF-8"?>
    <informationTable xmlns="http://www.sec.gov/edgar/document/thirteenf/informationtable">
      <infoTable>
        <nameOfIssuer>APPLE INC</nameOfIssuer>
        <titleOfClass>COM</titleOfClass>
        <cusip>037833100</cusip>
        <value>200000000</value>
        <shrsOrPrnAmt><sshPrnamt>1000000</sshPrnamt><sshPrnamtType>SH</sshPrnamtType></shrsOrPrnAmt>
      </infoTable>
      <infoTable>
        <nameOfIssuer>APPLE INC</nameOfIssuer>
        <titleOfClass>COM</titleOfClass>
        <cusip>037833100</cusip>
        <value>100000000</value>
        <shrsOrPrnAmt><sshPrnamt>500000</sshPrnamt><sshPrnamtType>SH</sshPrnamtType></shrsOrPrnAmt>
      </infoTable>
      <infoTable>
        <nameOfIssuer>NVIDIA CORP</nameOfIssuer>
        <titleOfClass>PUT</titleOfClass>
        <cusip>67066G104</cusip>
        <value>50000000</value>
        <putCall>Put</putCall>
        <shrsOrPrnAmt><sshPrnamt>100000</sshPrnamt><sshPrnamtType>SH</sshPrnamtType></shrsOrPrnAmt>
      </infoTable>
      <infoTable>
        <nameOfIssuer>TAIWAN SEMICONDUCTOR MFG LTD</nameOfIssuer>
        <titleOfClass>SPONSORED ADS</titleOfClass>
        <cusip>874039100</cusip>
        <value>100000000</value>
        <shrsOrPrnAmt><sshPrnamt>500000</sshPrnamt><sshPrnamtType>SH</sshPrnamtType></shrsOrPrnAmt>
      </infoTable>
    </informationTable>"""
    rows = parse_infotable_xml(sample_xml_usd)
    assert len(rows) == 2, f"Expected 2 aggregated equity rows, got {len(rows)}"
    assert rows[0]["cusip"] == "037833100" and rows[0]["shares"] == 1500000 and rows[0]["valueUsd"] == 300000000

    # Test 2: Thousands-of-USD auto detection (pre-2023 filings)
    sample_xml_k = sample_xml_usd.replace("200000000", "200000").replace("100000000", "100000")
    rows_k = parse_infotable_xml(sample_xml_k)
    assert rows_k[0]["valueUsd"] == 300000000, f"Expected scaled USD 300M, got {rows_k[0]['valueUsd']}"

    # Test 3: Amendment deduplication
    sub = {
        "filings": {
            "recent": {
                "form": ["13F-HR/A", "13F-HR", "13F-HR"],
                "filingDate": ["2026-11-20", "2026-11-14", "2026-08-14"],
                "reportDate": ["2026-09-30", "2026-09-30", "2026-06-30"],
                "accessionNumber": ["0001-26-000003", "0001-26-000002", "0001-26-000001"],
            }
        }
    }
    picked = select_latest_two_13f_filings(sub)
    assert len(picked) == 2 and picked[0]["accession"] == "0001-26-000003" and picked[1]["reportDate"] == "2026-06-30"

    # Test 4: Diff calculation (new, add, clear)
    prev = [
        {"cusip": "037833100", "name": "APPLE INC", "valueUsd": 200000000, "shares": 1000000},
        {"cusip": "060505104", "name": "BANK OF AMERICA CORP", "valueUsd": 50000000, "shares": 1200000},
    ]
    top_h, top_m, donut, total_b = compute_holdings_diff(rows, prev, CURATED_CUSIP_TICKER)
    actions = {h["ticker"]: h["action"] for h in top_h}
    assert actions["AAPL"] == "add" and actions["TSM"] == "new" and actions["BAC"] == "clear"
    assert total_b == 0.4, f"Expected 0.4B, got {total_b}"
    assert len(top_m) == 3 and len(donut) >= 2

    # Test 5: Ticker inference
    assert infer_ticker_from_name("APPLE INC", "037833100") == "AAPL"
    assert infer_ticker_from_name("TAIWAN SEMICONDUCTOR", "000000000") == "TSM"

    # Test 6: Empty XML returns []
    assert parse_infotable_xml("<informationTable></informationTable>") == []

    print("13F self-test PASSED: 6/6 tests OK")


def main() -> int:
    parser = argparse.ArgumentParser(description="Fetch SEC EDGAR Form 13F Smart Money holdings.")
    parser.add_argument("--out-dir", default="data/aetf", help="Output directory for smart_money_13f.json")
    parser.add_argument("--self-test", action="store_true", help="Run unit tests and exit")
    args = parser.parse_args()

    if args.self_test:
        run_self_test()
        return 0

    payload = fetch_all_gurus()
    if not payload["gurus"]:
        print("[ERROR] No guru 13F data retrieved; keeping existing output if any.", file=sys.stderr)
        return 1

    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    out_file = out_dir / "smart_money_13f.json"
    out_file.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"[DONE] Wrote {len(payload['gurus'])} gurus to {out_file}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
