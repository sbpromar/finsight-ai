"""Extract annual segment disclosures from the tagged filing, including issuer tags."""
from collections import defaultdict
from datetime import date
import json
from pathlib import Path
import re
import warnings

from bs4 import BeautifulSoup, XMLParsedAsHTMLWarning
import streamlit as st

DATA_FILE = Path(__file__).with_name("segments_demo.json")
REVENUE = ("Revenues", "RevenueFromContractWithCustomerExcludingAssessedTax", "SalesRevenueNet")
SEGMENT_AXIS = "StatementBusinessSegmentsAxis"
PRODUCT_AXIS = "ProductOrServiceAxis"


def _local(tag: str) -> str:
    return tag.rsplit(":", 1)[-1]


def _label(member: str) -> str:
    member = member.removesuffix("Member")
    member = re.sub(r"(?<=[a-z0-9])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])", " ", member)
    return member.replace("Datacenter", "Data Center")


def extract_segments(html: str | bytes, current: date, prior: date | None) -> dict:
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", XMLParsedAsHTMLWarning)
        soup = BeautifulSoup(html, "lxml")
    usd_units = {unit.get("id") for unit in soup.find_all("xbrli:unit")
                 if unit.find("xbrli:measure") and _local(unit.find("xbrli:measure").get_text(strip=True)) == "USD"
                 and not unit.find("xbrli:divide")}
    periods = {current.isoformat()}
    if prior:
        periods.add(prior.isoformat())
    contexts = {}
    for context in soup.find_all("xbrli:context"):
        start, end = context.find("xbrli:startdate"), context.find("xbrli:enddate")
        if not (start and end):
            continue
        period = end.get_text(strip=True)
        if period not in periods or not 335 <= (date.fromisoformat(period) - date.fromisoformat(
                start.get_text(strip=True))).days <= 395:
            continue
        if context.find("xbrldi:typedmember"):
            continue
        dims = [(_local(dim.get("dimension", "")), _local(dim.get_text(strip=True)))
                for dim in context.find_all("xbrldi:explicitmember")]
        if not dims:
            continue
        for axis in (SEGMENT_AXIS, PRODUCT_AXIS):
            members = [member for key, member in dims if key == axis]
            other = [(key, member) for key, member in dims if key != axis]
            if len(members) == 1 and (not other or (
                    axis == SEGMENT_AXIS and other == [("ConsolidationItemsAxis", "OperatingSegmentsMember")])):
                if members[0] not in {"OperatingSegmentsMember", "CorporateNonSegmentMember",
                                      "CorporateAndReconcilingItemsMember"}:
                    contexts[context.get("id")] = axis, members[0], period
                break

    values = defaultdict(set)
    for node in soup.find_all("ix:nonfraction"):
        concept = _local(node.get("name", ""))
        context_key = node.get("contextref")
        if (concept not in (*REVENUE, "OperatingIncomeLoss") or context_key not in contexts
                or node.get("unitref") not in usd_units):
            continue
        number = node.get_text(strip=True).replace(",", "").replace(" ", "")
        if number in {"—", "–", "-", ""}:
            continue
        scale = node.get("scale", "0")
        if not re.fullmatch(r"\d+(?:\.\d+)?", number) or not re.fullmatch(r"-?\d{1,2}", scale):
            continue
        if not -12 <= int(scale) <= 12:
            continue
        signed = -1 if node.get("sign") == "-" else 1
        values[(*contexts[context_key], concept)].add(signed * float(number) * 10 ** int(scale))

    def unique(axis, member, period, concepts):
        for concept in concepts:
            candidates = values.get((axis, member, period, concept), set())
            if len(candidates) == 1:
                return next(iter(candidates))
        return None

    result = {}
    for axis, key in ((SEGMENT_AXIS, "segments"), (PRODUCT_AXIS, "products")):
        members = {member for candidate_axis, member, _, _ in values if candidate_axis == axis}
        rows = []
        for member in sorted(members):
            revenue = unique(axis, member, current.isoformat(), REVENUE)
            if revenue is None or revenue <= 0:
                continue
            rows.append({
                "name": _label(member),
                "revenue": revenue,
                "prior_revenue": unique(axis, member, prior.isoformat(), REVENUE) if prior else None,
                "operating_income": unique(axis, member, current.isoformat(), ("OperatingIncomeLoss",)),
            })
        result[key] = sorted(rows, key=lambda row: row["revenue"], reverse=True)
    return result


@st.cache_data(show_spinner=False)
def load_demo_segments() -> dict:
    return json.loads(DATA_FILE.read_text(encoding="utf-8"))


@st.cache_data(ttl=3600, show_spinner=False)
def fetch_segments(ticker: str, accession: str, end: date, prior: date | None) -> dict:
    from edgar import Company

    filing = Company(ticker).get_filings(form="10-K", accession_number=accession).latest()
    if filing is None:
        return {}
    return extract_segments(filing.html(), end, prior)
