import yaml

def _resolve_llm(llm: dict) -> dict | None:
    if "openai_api_base" in llm:
        provider = "openai"
        api_base = llm["openai_api_base"]
    elif "anthropic_api_base" in llm:
        provider = "anthropic"
        api_base = llm["anthropic_api_base"]
    else:
        return None
    return {
        "model": llm["model"],
        "api_base": api_base,
        "api_key": llm.get("api_key", ""),
        "provider": provider,
    }

def get_model_info(provider_name):
    with open(f'{provider_name}.yaml', 'r') as file:
        config = yaml.safe_load(file)

    llm = config.get("llm", {})
    if llm:
        info = _resolve_llm(llm)
        if info:
            return {
                "model": info["model"],
                "api_base": info["api_base"],
                "api_key": info["api_key"],
            }
    return None

def get_openai_model_info(provider_name):
    with open(f'{provider_name}.yaml', 'r') as file:
        config = yaml.safe_load(file)

    llm = config.get("llm", {})
    if llm:
        info = _resolve_llm(llm)
        if info:
            return {
                "model": info["model"],
                "openai_api_base": info["api_base"],
                "openai_api_key": info["api_key"],
            }
    return None
