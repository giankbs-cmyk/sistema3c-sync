#!/usr/bin/env python3
"""
configurar_zonas.py — Sistema 3C × Intervals.icu
=================================================
Lê as zonas de treinamento do perfil.md de cada atleta e configura
automaticamente as zonas de pace e FC no Intervals.icu via API.

Uso:
    python configurar_zonas.py                        # todos os atletas
    python configurar_zonas.py --atleta "Gian"        # atleta específico
    python configurar_zonas.py --atleta "Gian" --dry-run  # prévia sem salvar

Dependências: pip install requests

Como funciona:
    1. Lê atletas_intervals.json para obter intervals_id, api_key e pasta do perfil
    2. Lê perfil.md do atleta e extrai a tabela de zonas
    3. Calcula threshold_pace (topo da Z3 = 100% da velocidade)
    4. Converte zonas para o formato do Intervals.icu:
       - pace_zones: % da velocidade de limiar (igual ao power_zones do ciclismo)
       - hr_zones: limites superiores absolutos em bpm
    5. PUT /api/v1/athlete/{id}/sport-settings/Run

Formato das zonas no perfil.md (tabela markdown):
    | Z0 (Recuperação)     | pace_min – pace_max | vel_min – vel_max km/h |
    | Z1 (Moderado)        | ...                  | ...                    |
    | Z2 (Pesado Extensivo)| ...                  | ...                    |
    | Z3 (Pesado Intensivo)| ...                  | ...                    |
    | Z4 (Severo)          | ...                  | ...                    |
    | Z5 (Extremo/Máximo)  | ...                  | ...                    |
"""

import os
import re
import sys
import json
import argparse
import requests
import base64
from pathlib import Path

# ─────────────────────────────────────────────
# CONFIG
# ─────────────────────────────────────────────

BASE_DIR   = Path(__file__).parent
ATHLETES   = BASE_DIR / "atletas_intervals.json"
ATLETAS_DIR = BASE_DIR.parent / "atletas"  # pasta com subpastas por atleta
BASE_URL   = "https://intervals.icu/api/v1"

# Nomes padrão das zonas no Intervals.icu (podem ser sobrescritos)
ZONE_NAMES_DEFAULT = [
    "Z0 Recuperação",
    "Z1 Moderado",
    "Z2 Pesado Extensivo",
    "Z3 Pesado Intensivo",
    "Z4 Severo (VO2max)",
    "Z5 Extremo",
]

# ─────────────────────────────────────────────
# AUTH
# ─────────────────────────────────────────────

def _auth(api_key: str) -> dict:
    token = base64.b64encode(f"API_KEY:{api_key}".encode()).decode()
    return {"Authorization": f"Basic {token}", "Content-Type": "application/json"}


# ─────────────────────────────────────────────
# LER PERFIL.MD
# ─────────────────────────────────────────────

def find_perfil(athlete_name: str) -> Path | None:
    """
    Localiza o perfil.md do atleta.
    Prioriza match exato de slug antes de busca parcial.
    """
    slug = athlete_name.lower().replace(" ", "_")

    # 1. Match exato da pasta
    exact = ATLETAS_DIR / slug / "perfil.md"
    if exact.exists():
        return exact

    # 2. Pasta que COMEÇA com o slug completo
    for p in sorted(ATLETAS_DIR.glob(f"{slug}*/perfil.md")):
        return p

    # 3. Slug sem acentos (fallback)
    import unicodedata
    slug_ascii = unicodedata.normalize("NFD", slug)
    slug_ascii = "".join(c for c in slug_ascii if unicodedata.category(c) != "Mn")
    for p in sorted(ATLETAS_DIR.glob(f"{slug_ascii}*/perfil.md")):
        return p

    # 4. Busca pelo nome completo em qualquer ordem dentro da pasta
    parts = slug.split("_")
    for p in ATLETAS_DIR.rglob("perfil.md"):
        folder = p.parent.name
        if all(part in folder for part in parts[:2]):  # primeiros 2 tokens
            return p

    return None


def parse_pace(pace_str: str) -> float | None:
    """
    Converte 'MM:SS' ou 'M:SS' para segundos por km.
    Ex: '3:37' → 217.0, '04:49' → 289.0
    """
    pace_str = pace_str.strip()
    m = re.match(r"(\d+):(\d+)", pace_str)
    if m:
        return int(m.group(1)) * 60 + int(m.group(2))
    return None


def parse_velocity(vel_str: str) -> float | None:
    """
    Converte string de velocidade para float km/h.
    Ex: '16,60' → 16.6, '16.6' → 16.6
    """
    vel_str = vel_str.strip().replace(",", ".")
    try:
        return float(vel_str)
    except Exception:
        return None


def extract_zones_from_perfil(perfil_path: Path) -> dict | None:
    """
    Extrai dados de zonas da tabela markdown no perfil.md.

    Retorna:
    {
        "zones": [
            {"name": "Z0 Recuperação", "vel_min": 8.3, "vel_max": 12.45,
             "pace_slow": "7:14", "pace_fast": "4:49",
             "hr_min": 90, "hr_max": 125},
            ...
        ],
        "threshold_vel": 16.6,   # km/h — topo da Z3
        "threshold_pace": 217,   # seg/km — topo da Z3
        "max_hr": 182,
    }
    """
    text = perfil_path.read_text(encoding="utf-8")

    zones = []

    # Padrão da tabela de zonas:
    # | Z0 (Recuperação)     | 9:14 – 6:36 | 6,50 – 9,10 km/h |
    # OU com FC:
    # | Z0 Recuperação | 90 | 125 | 8,3 | 12,45 | 07:14 | 04:49 |

    # Tentar formato simples (sem FC): | ZX ... | pace_slow – pace_fast | vel_min – vel_max |
    pattern_simple = re.compile(
        r"\|\s*(Z\d[^|]*?)\s*\|\s*([\d:,\.]+)\s*[–\-]+\s*([\d:,\.]+)\s*\|\s*([\d,\.]+)\s*[–\-]+\s*([\d,\.]+)",
        re.IGNORECASE
    )

    # Tentar formato com FC: | ZX | fc_min | fc_max | vel_min | vel_max | pace_slow | pace_fast |
    pattern_fc = re.compile(
        r"\|\s*(Z\d[^|]*?)\s*\|\s*(\d+)\s*\|\s*(\d+)\s*\|\s*([\d,\.]+)\s*\|\s*([\d,\.]+)\s*\|\s*([\d:]+)\s*\|\s*([\d:]+)",
        re.IGNORECASE
    )

    # Tentar formato intermediário: | ZX | pace_slow – pace_fast | vel_min – vel_max km/h |
    pattern_alt = re.compile(
        r"\|\s*(Z\d[^|]*?)\s*\|\s*([\d:,\.]+)\s*[–\-]+\s*([\d:,\.]+)\s*\|\s*([\d,\.]+)\s*[–\-]+\s*([\d,\.]+)\s*km",
        re.IGNORECASE
    )

    for line in text.split("\n"):
        if not line.strip().startswith("|"):
            continue

        # Formato com FC
        m = pattern_fc.search(line)
        if m:
            zones.append({
                "name": m.group(1).strip(),
                "hr_min": int(m.group(2)),
                "hr_max": int(m.group(3)),
                "vel_min": parse_velocity(m.group(4)),
                "vel_max": parse_velocity(m.group(5)),
                "pace_slow_str": m.group(6),
                "pace_fast_str": m.group(7),
                "pace_slow": parse_pace(m.group(6)),
                "pace_fast": parse_pace(m.group(7)),
            })
            continue

        # Formato simples (pace | vel)
        m = pattern_simple.search(line) or pattern_alt.search(line)
        if m:
            # group(2/3) podem ser pace ou vel dependendo da ordem
            # Detectar: se contém ':', é pace; caso contrário, é vel
            val2 = m.group(2).strip()
            val3 = m.group(3).strip()
            val4 = m.group(4).strip()
            val5 = m.group(5).strip()

            if ":" in val2:
                # grupo 2/3 = pace, grupo 4/5 = vel
                zones.append({
                    "name": m.group(1).strip(),
                    "pace_slow_str": val2,
                    "pace_fast_str": val3,
                    "pace_slow": parse_pace(val2),
                    "pace_fast": parse_pace(val3),
                    "vel_min": parse_velocity(val4),
                    "vel_max": parse_velocity(val5),
                })
            else:
                # grupo 2/3 = vel, grupo 4/5 = pace (inverted)
                zones.append({
                    "name": m.group(1).strip(),
                    "vel_min": parse_velocity(val2),
                    "vel_max": parse_velocity(val3),
                    "pace_slow_str": val4,
                    "pace_fast_str": val5,
                    "pace_slow": parse_pace(val4),
                    "pace_fast": parse_pace(val5),
                })

    if not zones:
        return None

    # Ordenar por Z0, Z1, Z2, Z3, Z4, Z5
    def zone_order(z):
        m = re.search(r"Z(\d)", z["name"])
        return int(m.group(1)) if m else 99

    zones.sort(key=zone_order)

    # Threshold = topo da Z3 (velocidade máxima da Z3 = 100%)
    z3 = next((z for z in zones if re.search(r"Z3", z["name"], re.I)), None)
    if not z3:
        print("  [AVISO] Z3 não encontrada no perfil — não é possível calcular limiar.")
        return None

    threshold_vel = z3.get("vel_max")
    threshold_pace = z3.get("pace_fast")  # pace mais rápido da Z3 = topo da Z3

    # max_hr = hr_max da Z5 (se disponível)
    z5 = next((z for z in zones if re.search(r"Z5", z["name"], re.I)), None)
    max_hr = z5.get("hr_max") if z5 else None

    return {
        "zones": zones,
        "threshold_vel": threshold_vel,
        "threshold_pace": threshold_pace,
        "max_hr": max_hr,
    }


# ─────────────────────────────────────────────
# CONVERTER PARA FORMATO INTERVALS.ICU
# ─────────────────────────────────────────────

def build_pace_zones(zones: list, threshold_vel: float) -> list[int]:
    """
    Converte limites de zona para % da velocidade de limiar.
    Retorna array com 6 valores (limites superiores), último = 999.

    Intervals.icu usa o mesmo formato do power_zones (% do FTP/limiar).
    Para pace, usa % da velocidade de limiar (não % do pace).
    Ex: threshold_vel = 16.6 km/h
        Z0 max = 12.45 km/h → 75%
        Z3 max = 16.6 km/h  → 100%
        Z5 max = 19.92 km/h → 120%
    """
    result = []
    for z in zones:
        vel_max = z.get("vel_max")
        if vel_max and threshold_vel:
            pct = round((vel_max / threshold_vel) * 100)
        else:
            pct = None
        result.append(pct)

    # Último valor = 999 (sem limite superior para a zona mais intensa)
    if result:
        result[-1] = 999

    return result


def build_hr_zones(zones: list) -> list[int] | None:
    """
    Converte limites superiores de FC para o formato do Intervals.icu.
    Garante array monotonicamente crescente (Intervals.icu exige).

    Zonas SISRUN podem ter sobreposição (ex: Z1 max=160, Z2 max=158).
    Nesse caso, usa o maior valor acumulado para garantir ordem crescente.
    """
    hr_maxes = []
    for z in zones:
        hr_max = z.get("hr_max")
        if hr_max:
            hr_maxes.append(int(hr_max))

    if not hr_maxes:
        return None

    # Garantir ordem crescente — Intervals.icu rejeita arrays não-monotônicos
    for i in range(1, len(hr_maxes)):
        if hr_maxes[i] <= hr_maxes[i - 1]:
            hr_maxes[i] = hr_maxes[i - 1] + 1  # bump mínimo para manter ordem

    return hr_maxes


# ─────────────────────────────────────────────
# INTERVALS.ICU API
# ─────────────────────────────────────────────

def get_sport_settings(athlete_id: str, api_key: str, sport: str = "Run") -> dict | None:
    """GET /api/v1/athlete/{id}/sport-settings/{sport}"""
    url = f"{BASE_URL}/athlete/{athlete_id}/sport-settings/{sport}"
    r = requests.get(url, headers=_auth(api_key), timeout=15)
    if r.status_code == 200:
        return r.json()
    print(f"  [ERRO] GET sport-settings: {r.status_code} — {r.text[:200]}")
    return None


def put_sport_settings(athlete_id: str, api_key: str, settings_id: int, payload: dict) -> bool:
    """PUT /api/v1/athlete/{id}/sport-settings/{settings_id}"""
    url = f"{BASE_URL}/athlete/{athlete_id}/sport-settings/{settings_id}"
    r = requests.put(url, headers=_auth(api_key), json=payload, timeout=15)
    if r.status_code in (200, 204):
        return True
    print(f"  [ERRO] PUT sport-settings: {r.status_code} — {r.text[:300]}")
    return False


# ─────────────────────────────────────────────
# MAIN: configurar atleta
# ─────────────────────────────────────────────

def configure_athlete(athlete_name: str, config: dict, dry_run: bool = False):
    intervals_id = config.get("intervals_id")
    api_key      = config.get("api_key")

    if not intervals_id or not api_key:
        print(f"  [SKIP] {athlete_name}: intervals_id ou api_key não configurados.")
        return

    print(f"\n{'─'*55}")
    print(f"Atleta: {athlete_name}  ({intervals_id})")

    # 1. Localizar perfil.md
    perfil_path = find_perfil(athlete_name)
    if not perfil_path:
        print(f"  [ERRO] perfil.md não encontrado para '{athlete_name}'")
        print(f"         Pasta buscada: {ATLETAS_DIR}")
        return

    print(f"  Perfil: {perfil_path.relative_to(BASE_DIR.parent)}")

    # 2. Extrair zonas do perfil
    zone_data = extract_zones_from_perfil(perfil_path)
    if not zone_data:
        print(f"  [ERRO] Não foi possível extrair zonas do perfil.md")
        print(f"         Verifique se a tabela de zonas segue o formato esperado.")
        return

    zones           = zone_data["zones"]
    threshold_vel   = zone_data["threshold_vel"]
    threshold_pace  = zone_data["threshold_pace"]
    max_hr          = zone_data["max_hr"]

    if not threshold_vel or not threshold_pace:
        print(f"  [ERRO] Não foi possível determinar o limiar (topo da Z3 ausente no perfil)")
        return

    # Formatar threshold para exibição
    tp_min = int(threshold_pace) // 60
    tp_sec = int(threshold_pace) % 60
    print(f"  Limiar detectado: {threshold_vel:.2f} km/h = {tp_min}:{tp_sec:02d} min/km")

    # 3. Converter zonas
    pace_zones = build_pace_zones(zones, threshold_vel)
    hr_zones   = build_hr_zones(zones)
    zone_names = []
    for z in zones:
        # Normalizar nome para padrão Sistema 3C
        n = z["name"]
        zn = re.search(r"Z(\d)", n)
        idx = int(zn.group(1)) if zn else 99
        if idx < len(ZONE_NAMES_DEFAULT):
            zone_names.append(ZONE_NAMES_DEFAULT[idx])
        else:
            zone_names.append(n)

    # Exibir zonas calculadas
    print(f"\n  Zonas de pace (% velocidade de limiar):")
    for i, (z, pct) in enumerate(zip(zones, pace_zones)):
        vmin = z.get("vel_min", "?")
        vmax = z.get("vel_max", "?")
        ps   = z.get("pace_slow_str", "?")
        pf   = z.get("pace_fast_str", "?")
        print(f"    {zone_names[i]:<30} {pct:>4}%   ({vmin}–{vmax} km/h | {ps}–{pf} min/km)")

    if hr_zones:
        print(f"\n  Zonas de FC (limites superiores em bpm):")
        for i, (z, hr_max) in enumerate(zip(zones, hr_zones)):
            hr_min = z.get("hr_min", "?")
            print(f"    {zone_names[i]:<30} {hr_min}–{hr_max} bpm")

    # 4. Montar payload (antes do GET para dry-run poder sair antes)
    # Intervals.icu armazena threshold_pace em m/s (metros por segundo — velocidade, NÃO pace)
    # Converter: sec/km → m/s = 1000 / sec_km
    # Ex: threshold 3:37/km = 217 sec/km → 1000/217 = 4.608 m/s
    threshold_pace_ms = round(1000 / threshold_pace, 6)

    payload = {
        "threshold_pace": threshold_pace_ms,
        "pace_zones":     pace_zones,
        "pace_zone_names": zone_names,
    }

    # Adicionar zonas de FC se disponíveis no perfil
    if hr_zones and max_hr:
        # Intervals.icu usa lthr (lactate threshold HR) = hr_max da Z3
        z3 = next((z for z in zones if re.search(r"Z3", z["name"], re.I)), None)
        if z3 and z3.get("hr_max"):
            payload["lthr"]    = int(z3["hr_max"])
        payload["max_hr"]  = int(max_hr)
        payload["hr_zones"] = hr_zones
        payload["hr_zone_names"] = zone_names  # usar mesmos nomes

    if dry_run:
        print(f"\n  [DRY-RUN] Payload que seria enviado para:")
        print(f"  PUT /api/v1/athlete/{intervals_id}/sport-settings/Run")
        print(f"  {json.dumps(payload, indent=4, ensure_ascii=False)}")
        print(f"\n  [DRY-RUN] Nenhuma alteração feita.")
        return

    # 5. Buscar settings_id atual
    print(f"\n  Buscando configurações atuais no Intervals.icu...")
    current = get_sport_settings(intervals_id, api_key, "Run")
    if not current:
        return

    settings_id = current["id"]
    print(f"  Settings ID: {settings_id}")
    print(f"  threshold_pace atual: {current.get('threshold_pace')} → será: {threshold_pace_ms} m/s ({tp_min}:{tp_sec:02d} min/km)")
    print(f"  pace_zones atual: {current.get('pace_zones')} → será: {pace_zones}")

    # 6. Enviar para Intervals.icu
    print(f"\n  Enviando configuração para Intervals.icu...")
    ok = put_sport_settings(intervals_id, api_key, settings_id, payload)
    if ok:
        print(f"  ✓ Zonas configuradas com sucesso!")
        print(f"  ✓ threshold_pace = {threshold_pace_ms} m/s = {tp_min}:{tp_sec:02d} min/km")
        print(f"  ✓ pace_zones = {pace_zones}")
        if hr_zones:
            print(f"  ✓ hr_zones = {hr_zones}")
    else:
        print(f"  ✗ Falha ao configurar zonas. Verifique o log acima.")


# ─────────────────────────────────────────────
# MAIN
# ─────────────────────────────────────────────

def main():
    parser = argparse.ArgumentParser(
        description="Configura zonas no Intervals.icu a partir do perfil.md do atleta (Sistema 3C)"
    )
    parser.add_argument("--atleta", type=str, help="Nome do atleta (conforme atletas_intervals.json)")
    parser.add_argument("--dry-run", action="store_true",
                        help="Exibe o payload sem enviar ao Intervals.icu")
    args = parser.parse_args()

    if not ATHLETES.exists():
        print(f"Arquivo não encontrado: {ATHLETES}")
        sys.exit(1)

    with open(ATHLETES, encoding="utf-8") as f:
        athletes = json.load(f)

    # Remover chave de instruções
    athletes = {k: v for k, v in athletes.items() if not k.startswith("_")}

    # Filtrar por atleta específico
    if args.atleta:
        if args.atleta not in athletes:
            print(f"Atleta '{args.atleta}' não encontrado em atletas_intervals.json.")
            sys.exit(1)
        athletes = {args.atleta: athletes[args.atleta]}

    # Filtrar apenas ativos
    athletes = {k: v for k, v in athletes.items() if v.get("ativo", True)}

    print("Sistema 3C × Intervals.icu — Configurador de Zonas")
    print(f"Atletas: {len(athletes)}")
    if args.dry_run:
        print("[DRY-RUN] Nenhuma alteração será feita no Intervals.icu\n")

    for name, config in athletes.items():
        configure_athlete(name, config, dry_run=args.dry_run)

    print(f"\n{'='*55}")
    print("Concluído!")


if __name__ == "__main__":
    main()
