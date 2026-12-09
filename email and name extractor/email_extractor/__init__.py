"""email_extractor - a fast, polite website email harvester."""
from .crawler import Crawler, CrawlConfig, CrawlResult, crawl_site
from .extract import extract, extract_from_html, extract_from_text, unique
from .validate import validate, is_valid_syntax, domain_has_mx

__version__ = "1.0.0"
__all__ = [
    "Crawler", "CrawlConfig", "CrawlResult", "crawl_site",
    "extract", "extract_from_html", "extract_from_text", "unique",
    "validate", "is_valid_syntax", "domain_has_mx",
]
