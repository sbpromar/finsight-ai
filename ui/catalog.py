"""ui/catalog.py
Stock catalog for the landing screen.
Add or edit rows freely: (display name, Yahoo Finance ticker, short tag).

Only US listings (USD) and Indian NSE listings (INR) are included, because the
metric cards and 3D chart currently label prices as $ or ₹ only.
"""
import re

# One-click featured cards: (icon, name, tag, ticker)
FEATURED = [
    ("🟢", "NVIDIA", "США · ИИ-чипы", "NVDA"),
    ("🍎", "Apple", "США · Потребительские технологии", "AAPL"),
    ("🛢️", "Reliance", "Индия · NSE", "RELIANCE.NS"),
    ("💻", "Infosys", "Индия · IT-услуги", "INFY.NS"),
    ("⚡", "Tesla", "США · Электромобили", "TSLA"),
    ("🏢", "TCS", "Индия · IT-услуги", "TCS.NS"),
]

CATALOG = {
    "🇺🇸 Технологии США": [
        ("Microsoft", "MSFT", "Софт и облако"),
        ("Alphabet", "GOOGL", "Поиск и ИИ"),
        ("Amazon", "AMZN", "E-commerce и облако"),
        ("Meta", "META", "Соцсети"),
        ("Netflix", "NFLX", "Стриминг"),
        ("AMD", "AMD", "Чипы"),
        ("Intel", "INTC", "Чипы"),
        ("Broadcom", "AVGO", "Полупроводники"),
        ("Oracle", "ORCL", "Корпоративный софт"),
        ("Salesforce", "CRM", "Облачный софт"),
        ("Adobe", "ADBE", "Креативный софт"),
        ("Palantir", "PLTR", "Аналитика данных"),
    ],
    "🏦 Голубые фишки США": [
        ("JPMorgan Chase", "JPM", "Банки"),
        ("Visa", "V", "Платежи"),
        ("Mastercard", "MA", "Платежи"),
        ("Berkshire Hathaway", "BRK-B", "Конгломерат"),
        ("Walmart", "WMT", "Ритейл"),
        ("Coca-Cola", "KO", "Напитки"),
        ("Disney", "DIS", "Медиа"),
        ("Nike", "NKE", "Одежда"),
        ("Boeing", "BA", "Авиакосмос"),
        ("Pfizer", "PFE", "Фарма"),
        ("Exxon Mobil", "XOM", "Энергетика"),
        ("Johnson & Johnson", "JNJ", "Здравоохранение"),
    ],
    "🇮🇳 Крупные компании Индии": [
        ("HDFC Bank", "HDFCBANK.NS", "Банки"),
        ("ICICI Bank", "ICICIBANK.NS", "Банки"),
        ("State Bank of India", "SBIN.NS", "Банки"),
        ("Axis Bank", "AXISBANK.NS", "Банки"),
        ("Kotak Mahindra Bank", "KOTAKBANK.NS", "Банки"),
        ("Bharti Airtel", "BHARTIARTL.NS", "Телеком"),
        ("Larsen & Toubro", "LT.NS", "Инфраструктура"),
        ("ITC", "ITC.NS", "FMCG"),
        ("Hindustan Unilever", "HINDUNILVR.NS", "FMCG"),
        ("Wipro", "WIPRO.NS", "IT-услуги"),
        ("Tata Steel", "TATASTEEL.NS", "Металлы"),
        ("Bajaj Finance", "BAJFINANCE.NS", "Финансы"),
    ],
    "🌏 Мировые (ADR в $)": [
        ("TSMC", "TSM", "Тайвань · чипы"),
        ("Toyota", "TM", "Япония · авто"),
        ("Sony", "SONY", "Япония · электроника"),
        ("Alibaba", "BABA", "Китай · e-commerce"),
        ("Novo Nordisk", "NVO", "Дания · фарма"),
        ("ASML", "ASML", "Нидерланды · оборудование для чипов"),
        ("SAP", "SAP", "Германия · софт"),
        ("Shell", "SHEL", "Британия · энергетика"),
    ],
}


def make_query(name: str, ticker: str) -> str:
    """The ticker in brackets lets agent.py skip the Gemini extraction call."""
    return f"Analyse {name} ({ticker})"


def search_catalog(text: str, limit: int = 12) -> list:
    """Case-insensitive match on name or ticker. Returns [(name, ticker, tag), ...]."""
    q = re.sub(r"\s+", " ", (text or "").strip().lower())
    if not q:
        return []
    hits = []
    for items in CATALOG.values():
        for name, ticker, tag in items:
            if q in name.lower() or q in ticker.lower():
                hits.append((name, ticker, tag))
    return hits[:limit]