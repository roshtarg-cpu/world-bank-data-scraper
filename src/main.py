"""World Bank Data Scraper — Apify Actor

Fetches economic indicators from the World Bank Open Data API (api.worldbank.org).
No API key required. Compatible with Claude, ChatGPT, and AI agents via Apify MCP.
"""

import asyncio
import json
import logging
from datetime import datetime, timezone
from typing import Optional

import httpx
from apify import Actor

logger = logging.getLogger(__name__)

BASE_URL = "https://api.worldbank.org/v2"

# Common indicator presets for documentation
COMMON_INDICATORS = {
    "NY.GDP.MKTP.CD": "GDP (current US$)",
    "SP.POP.TOTL": "Population, total",
    "FP.CPI.TOTL.ZG": "Inflation, consumer prices (annual %)",
    "SL.UEM.TOTL.ZS": "Unemployment, total (% of total labor force)",
    "NE.EXP.GNFS.ZS": "Exports of goods and services (% of GDP)",
    "NE.IMP.GNFS.ZS": "Imports of goods and services (% of GDP)",
    "BX.KLT.DINV.WD.GD.ZS": "Foreign direct investment, net inflows (% of GDP)",
    "SE.ADT.LITR.ZS": "Literacy rate, adult total (% of people ages 15 and above)",
    "SP.DYN.LE00.IN": "Life expectancy at birth, total (years)",
    "EN.ATM.CO2E.PC": "CO2 emissions (metric tons per capita)",
}


async def fetch_indicator_data(
    client: httpx.AsyncClient,
    indicator: str,
    country_codes: list,
    start_year: int,
    end_year: int,
    max_results: int,
    include_nulls: bool,
) -> list:
    """Fetch data for a single indicator across countries/years."""
    results = []
    
    # Build country filter
    if country_codes:
        country_str = ";".join(country_codes)
    else:
        country_str = "all"
    
    page = 1
    per_page = 100
    
    while len(results) < max_results:
        remaining = max_results - len(results)
        fetch_size = min(per_page, remaining if remaining > 0 else per_page)
        
        url = f"{BASE_URL}/country/{country_str}/indicator/{indicator}"
        params = {
            "format": "json",
            "per_page": fetch_size,
            "page": page,
            "date": f"{start_year}:{end_year}",
            "mrv": 1 if start_year == end_year else None,
        }
        # Remove None values
        params = {k: v for k, v in params.items() if v is not None}
        
        try:
            for attempt in range(3):
                try:
                    resp = await client.get(url, params=params, timeout=30.0)
                    resp.raise_for_status()
                    break
                except (httpx.HTTPError, httpx.TimeoutException) as e:
                    if attempt == 2:
                        raise
                    logger.warning(f"Attempt {attempt+1} failed for {indicator}: {e}, retrying...")
                    await asyncio.sleep(2 ** attempt)
            
            data = resp.json()
            
            if not isinstance(data, list) or len(data) < 2:
                logger.warning(f"Unexpected response format for {indicator}")
                break
            
            meta = data[0]
            items = data[1] or []
            
            scraped_at = datetime.now(timezone.utc).isoformat()
            
            for item in items:
                value = item.get("value")
                
                # Skip null values unless explicitly requested
                if value is None and not include_nulls:
                    continue
                
                indicator_info = item.get("indicator", {})
                country_info = item.get("country", {})
                
                result = {
                    "countryCode": country_info.get("id") or None,
                    "countryName": country_info.get("value") or None,
                    "indicatorId": indicator_info.get("id") or indicator,
                    "indicatorName": indicator_info.get("value") or COMMON_INDICATORS.get(indicator, indicator),
                    "year": item.get("date") or None,
                    "value": str(value) if value is not None else None,
                    "unit": item.get("unit") or None,
                    "scrapedAt": scraped_at,
                }
                results.append(result)
                
                if len(results) % 10 == 0:
                    logger.info(f"Collected {len(results)} results so far...")
            
            # Check if there are more pages
            total_pages = meta.get("pages", 1)
            if page >= total_pages or len(results) >= max_results:
                break
            
            page += 1
            
        except Exception as e:
            logger.error(f"Failed to fetch {indicator} page {page}: {e}")
            if page == 1:
                # First page failed — log and skip this indicator
                break
            # Partial data is better than none
            break
    
    return results[:max_results]


async def main():
    """Main actor entrypoint."""
    async with Actor:
        # Get input
        actor_input = await Actor.get_input() or {}
        
        indicators = actor_input.get("indicators") or ["NY.GDP.MKTP.CD", "SP.POP.TOTL", "FP.CPI.TOTL.ZG"]
        countries = actor_input.get("countries") or []
        start_year = actor_input.get("startYear") or 2015
        end_year = actor_input.get("endYear") or 2024
        max_results = actor_input.get("maxResults") or 50
        include_nulls = actor_input.get("includeNullValues") or False
        
        # Validate inputs
        if not indicators:
            indicators = ["NY.GDP.MKTP.CD"]
        
        if start_year > end_year:
            start_year, end_year = end_year, start_year
        
        logger.info(f"Fetching {len(indicators)} indicator(s) for "
                    f"{'all countries' if not countries else len(countries)} countries, "
                    f"years {start_year}-{end_year}, max {max_results} results")
        
        # Distribute max_results across indicators
        per_indicator_max = max(10, max_results // max(len(indicators), 1))
        
        total_pushed = 0
        
        async with httpx.AsyncClient(
            headers={"User-Agent": "Mozilla/5.0 (compatible; ApifyBot/1.0)"},
            follow_redirects=True,
        ) as client:
            for indicator in indicators:
                if total_pushed >= max_results:
                    break
                
                remaining = max_results - total_pushed
                limit = min(per_indicator_max, remaining)
                
                logger.info(f"Fetching indicator: {indicator} (limit: {limit})")
                
                try:
                    items = await fetch_indicator_data(
                        client=client,
                        indicator=indicator,
                        country_codes=countries,
                        start_year=start_year,
                        end_year=end_year,
                        max_results=limit,
                        include_nulls=include_nulls,
                    )
                    
                    for item in items:
                        await Actor.push_data(item)
                        total_pushed += 1
                    
                    logger.info(f"Pushed {len(items)} results for {indicator}")
                    
                except Exception as e:
                    logger.error(f"Failed to process indicator {indicator}: {e}")
                    continue
        
        logger.info(f"Actor complete. Total results pushed: {total_pushed}")
