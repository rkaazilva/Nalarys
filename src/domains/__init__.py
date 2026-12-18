from typing import Dict, Optional, Type
from src.domains.base_domain import BaseDomainConfig
from src.domains.fashion_konveksi import FashionKonveksiDomain
from src.domains.fnb_retail import FnBRetailDomain
from src.domains.generic_domain import BUILTIN_INDUSTRY_PROFILES, GenericIndustryDomain

DOMAIN_REGISTRY: Dict[str, Type[BaseDomainConfig]] = {
    "fashion_konveksi": FashionKonveksiDomain,
    "fnb_retail": FnBRetailDomain,
}


def get_available_industries() -> Dict[str, str]:
    """Returns ordered mapping {domain_key: human_readable_label} for UI selectors."""
    return {k: v["label"] for k, v in BUILTIN_INDUSTRY_PROFILES.items()}


def get_domain_label(domain_type: Optional[str]) -> str:
    """Returns a friendly Indonesian label for any built-in or custom domain_type."""
    if not domain_type:
        return BUILTIN_INDUSTRY_PROFILES["general_brand"]["label"]
    if domain_type in BUILTIN_INDUSTRY_PROFILES:
        return BUILTIN_INDUSTRY_PROFILES[domain_type]["label"]
    return GenericIndustryDomain._humanize_slug(domain_type)


def get_domain_config(domain_type: str = "fashion_konveksi") -> BaseDomainConfig:
    """
    Factory returning domain config for specialized verticals, built-in SaaS profiles,
    or arbitrary user-defined custom industries.
    """
    if domain_type in DOMAIN_REGISTRY:
        return DOMAIN_REGISTRY[domain_type]()
    if domain_type in BUILTIN_INDUSTRY_PROFILES:
        return GenericIndustryDomain(domain_type=domain_type)
    return GenericIndustryDomain(domain_type=domain_type or "general_brand")


__all__ = [
    "BaseDomainConfig",
    "FashionKonveksiDomain",
    "FnBRetailDomain",
    "GenericIndustryDomain",
    "BUILTIN_INDUSTRY_PROFILES",
    "DOMAIN_REGISTRY",
    "get_available_industries",
    "get_domain_label",
    "get_domain_config",
]
