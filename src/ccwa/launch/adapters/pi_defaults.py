# feature_ids: CON-01, NFR-05
"""Resolve DSH route facts from the installed catalog without guessing protocols."""
from ccwa.core.errors import AppError
from ccwa.launch.adapters.common import mapping


def resolve_defaults(effective, catalog):
    value = mapping(effective)
    providers = mapping(value.get("providers", {}))
    for name, original in providers.items():
        route = mapping(original)
        default = mapping(catalog.get(name, {}))
        models = default.get("models", [])
        if not isinstance(models, list) or any(not isinstance(item, dict) for item in models):
            raise AppError("client_config_invalid")
        index = {item.get("id"): item for item in models}
        shared_apis = {item.get("api") for item in models}
        shared_api = next(iter(shared_apis)) if len(shared_apis) == 1 else None
        declared = route.get("models", [])
        if not isinstance(declared, list) or any(not isinstance(item, dict) for item in declared):
            raise AppError("client_config_invalid")
        selected = [index.get(item.get("id"), {}) for item in declared] if declared else models
        apis = {route.get("api") or item.get("api") or shared_api for item in selected}
        addresses = {route.get("baseURL") or item.get("baseURL") or default.get("baseURL") for item in selected}
        if "api" not in route and len(apis) == 1 and None not in apis:
            route["api"] = apis.pop()
        if "baseURL" not in route and len(addresses) == 1 and None not in addresses:
            route["baseURL"] = addresses.pop()
        if not route.get("api") or not route.get("baseURL"):
            raise AppError("client_config_invalid", details={"reason": "unresolved_pi_ai_route"})
        providers[name] = route
    value["providers"] = providers
    return value
