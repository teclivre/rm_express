import os
import time
import urllib.request
import urllib.parse
import json
from typing import List, Dict, Any, Optional

_CACHE_SUGESTOES: Dict[str, tuple[float, List[Dict[str, Any]]]] = {}
CACHE_TTL = 600

def _consultar_google_places(query: str) -> List[Dict[str, Any]]:
    """Consulta Google Places Autocomplete API se GOOGLE_MAPS_API_KEY estiver configurada."""
    api_key = os.getenv("GOOGLE_MAPS_API_KEY")
    if not api_key:
        return []

    try:
        base_url = "https://maps.googleapis.com/maps/api/place/autocomplete/json"
        params = {
            "input": query,
            "key": api_key,
            "components": "country:br",
            "location": "-23.1896,-45.8841",  # SJC central
            "radius": "40000",  # 40km
            "language": "pt-BR",
        }
        url = f"{base_url}?{urllib.parse.urlencode(params)}"
        with urllib.request.urlopen(url, timeout=3.0) as resp:
            data = json.loads(resp.read().decode("utf-8"))
            if data.get("status") == "OK":
                sugestoes = []
                for p in data.get("predictions", []):
                    desc = p.get("description", "")
                    place_id = p.get("place_id", "")
                    sugestoes.append({
                        "label": desc,
                        "logradouro": desc.split(",")[0],
                        "bairro": "São José dos Campos",
                        "cidade": "São José dos Campos",
                        "uf": "SP",
                        "cep": "12200-000",
                        "latitude": -23.1896,
                        "longitude": -45.8841,
                        "place_id": place_id,
                    })
                print(f"[Geocoding] Google Places sucesso: {len(sugestoes)} resultados.")
                return sugestoes
    except Exception as e:
        print(f"[Geocoding] Google Places falha: {e}")
    return []

def _buscar_via_cep(cep: str) -> Optional[Dict[str, Any]]:
    try:
        url = f"https://viacep.com.br/ws/{cep}/json/"
        with urllib.request.urlopen(url, timeout=3.0) as resp:
            data = json.loads(resp.read().decode("utf-8"))
            if "erro" not in data:
                print(f"[Geocoding] ViaCEP sucesso: {cep}")
                return {
                    "label": f"{data.get('logradouro')}, {data.get('bairro')} - {data.get('localidade')} - {data.get('uf')}",
                    "logradouro": data.get("logradouro"),
                    "bairro": data.get("bairro"),
                    "cidade": data.get("localidade"),
                    "uf": data.get("uf"),
                    "cep": data.get("cep"),
                    "latitude": -23.1896,
                    "longitude": -45.8841,
                }
    except Exception as e:
        print(f"[Geocoding] ViaCEP falha: {e}")
    return None

def sugerir_enderecos(query: str) -> List[Dict[str, Any]]:
    q_limpa = "".join(filter(str.isdigit, query))
    fallback_sjc = [
        {"label": "Jardim Aquarius, São José dos Campos - SP", "logradouro": "Jardim Aquarius", "bairro": "Jardim Aquarius", "cidade": "São José dos Campos", "uf": "SP", "cep": "12246-000", "latitude": -23.213, "longitude": -45.895},
        {"label": "Vila Ema, São José dos Campos - SP", "logradouro": "Vila Ema", "bairro": "Vila Ema", "cidade": "São José dos Campos", "uf": "SP", "cep": "12210-000", "latitude": -23.185, "longitude": -45.882},
        {"label": "Centro, São José dos Campos - SP", "logradouro": "Centro", "bairro": "Centro", "cidade": "São José dos Campos", "uf": "SP", "cep": "12210-000", "latitude": -23.189, "longitude": -45.884},
        {"label": "Rua Otávio Moraes Lopes, Jardim Americano, São José dos Campos - SP", "logradouro": "Rua Otávio Moraes Lopes", "bairro": "Jardim Americano", "cidade": "São José dos Campos", "uf": "SP", "cep": "12225-000", "latitude": -23.190, "longitude": -45.880},
    ]

    if len(q_limpa) == 8:
        res = _buscar_via_cep(q_limpa)
        return [res] if res else fallback_sjc

    q_text = query.strip().lower()
    if len(q_text) < 3:
        return []

    agora = time.time()
    if q_text in _CACHE_SUGESTOES:
        return _CACHE_SUGESTOES[q_text][1]

    # 1. Tenta Google Maps Places se configurado
    google_res = _consultar_google_places(query)
    if google_res:
        _CACHE_SUGESTOES[q_text] = (agora, google_res)
        return google_res

    # 2. Fallback para OpenStreetMap Nominatim
    params = {"q": f"{q_text}, São José dos Campos, SP", "format": "json", "addressdetails": "1", "limit": "5"}
    url = f"https://nominatim.openstreetmap.org/search?{urllib.parse.urlencode(params)}"
    req = urllib.request.Request(url, headers={"User-Agent": "RMExpress/1.0"})
    
    try:
        with urllib.request.urlopen(req, timeout=3.0) as response:
            data = json.loads(response.read().decode("utf-8"))
            print(f"[Geocoding] Nominatim sucesso ({q_text}): {len(data)} resultados.")
            sugestoes = []
            for item in data:
                addr = item.get("address", {})
                sugestoes.append({
                    "label": item.get("display_name", ""),
                    "logradouro": addr.get("road") or addr.get("suburb") or item.get("name", ""),
                    "bairro": addr.get("suburb") or addr.get("neighbourhood") or "Centro",
                    "cidade": addr.get("city") or "São José dos Campos",
                    "uf": addr.get("state", "SP"),
                    "cep": addr.get("postcode", "12200-000"),
                    "latitude": float(item.get("lat", -23.189)),
                    "longitude": float(item.get("lon", -45.884)),
                })
            if sugestoes:
                _CACHE_SUGESTOES[q_text] = (agora, sugestoes)
                return sugestoes
    except Exception as e:
        print(f"[Geocoding] Nominatim falha ({q_text}): {e}")

    # 3. Fallback local de SJC
    fallback = [f for f in fallback_sjc if q_text in f["label"].lower()]
    return fallback if fallback else fallback_sjc
