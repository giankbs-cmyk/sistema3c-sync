#!/usr/bin/env python3
"""
intervals_sync.py — Sistema 3C × Intervals.icu
================================================
Puxa atividades de corrida do Intervals.icu para cada atleta configurado
e grava na planilha Google Sheets (treinos_completos) no formato de
Feedbacks do Sistema 3C.

Uso:
    python intervals_sync.py                  # sync todos os atletas (últimos 14 dias)
    python intervals_sync.py --atleta Gian    # sync só um atleta
    python intervals_sync.py --dias 30        # janela de 30 dias

Credenciais:
    - Google Sheets: SERVICE_ACCOUNT_FILE env var (path do .json do service account)
      OU GOOGLE_CREDENTIALS_JSON (o conteúdo JSON como string — para GitHub Actions)
    - Intervals.icu: configurado em atletas_intervals.json

Dependências: pip install gspread google-auth requests
"""

import os
import json
import sys
import argparse
import requests
from datetime import datetime, timedelta
from pathlib import Path
import gspread
from google.oauth2.service_account import Credentials

# ─────────────────────────────────────────────
# CONFIGURAÇÕES GLOBAIS
# ─────────────────────────────────────────────

# ID da planilha Google Sheets (treinos_completos)
SHEET_ID = "1Y-yZBxn1VK-v_ogcUW66-78VIFW_Aw_YKXhEMVq-O1A"

# Aba de destino para dados consolidados de execução
# (além de atualizar as abas individuais por atleta)
RESUMO_ABA = "Resumo Completo"

# Janela padrão de sync (dias para trás a partir de hoje)
DIAS_PADRAO = 14

# Diretório do script
BASE_DIR = Path(__file__).parent

# Arquivo de configuração dos atletas
ATHLETES_CONFIG = BASE_DIR / "atletas_intervals.json"

# Colunas de EXECUÇÃO adicionadas ao lado das prescrições (a partir da col U = 21)
EXEC_COLS = {
    "status":     21,   # U: FEITO / NÃO FEITO / AVULSO / PARCIAL
    "data_real":  22,   # V: data da atividade real
    "distancia":  23,   # W: km reais
    "tempo":      24,   # X: hh:mm:ss
    "pace":       25,   # Y: min/km
    "fc_media":   26,   # Z: bpm médio
    "tss":        27,   # AA: Training Stress Score
    "ctl":        28,   # AB: Fitness (CTL)
    "atl":        29,   # AC: Fadiga (ATL)
    "tsb":        30,   # AD: Forma (TSB)
    "z0_min":     31,   # AE: minutos em Z0 (regenerativo)
    "z1_min":     32,   # AF: minutos em Z1 (moderado)
    "z2_min":     33,   # AG: minutos em Z2 (extensivo pesado)
    "z3_min":     34,   # AH: minutos em Z3 (limiar)
    "z4_min":     35,   # AI: minutos em Z4 (VO2max)
    "z5_min":     36,   # AJ: minutos em Z5 (velocidade)
}

SCOPES = [
    "https://www.googleapis.com/auth/spreadsheets",
    "https://www.googleapis.com/auth/drive.readonly",
]

# ─────────────────────────────────────────────
# INTERVALS.ICU API
# ─────────────────────────────────────────────

BASE_URL = "https://intervals.icu/api/v1"


def _auth(api_key: str):
    """Header de autenticação Basic para Intervals.icu."""
    import base64
    token = base64.b64encode(f"API_KEY:{api_key}".encode()).decode()
    return {"Authorization": f"Basic {token}"}


def fetch_activities(athlete_id: str, api_key: str, start_date: str, end_date: str) -> list:
    """
    Busca atividades do atleta entre start_date e end_date (formato YYYY-MM-DD).
    Retorna lista de dicts com os campos relevantes.
    """
    url = f"{BASE_URL}/athlete/{athlete_id}/activities"
    params = {
        "oldest": start_date,
        "newest": end_date,
        "types": "Run",  # só corrida
    }
    resp = requests.get(url, headers=_auth(api_key), params=params, timeout=15)
    resp.raise_for_status()
    raw = resp.json()

    activities = []
    _debug_printed = False  # imprime debug apenas para a 1ª atividade

    for act in raw:
        # ── DEBUG: imprime campos de zona da 1ª atividade para diagnóstico ──
        if not _debug_printed:
            _debug_printed = True
            print("\n  [DEBUG] Campos de zona encontrados na 1ª atividade:")
            zone_keys = [k for k in act.keys() if "zone" in k.lower() or "pace_z" in k.lower()]
            for k in zone_keys:
                print(f"    {k}: {act.get(k)}")
            print(f"    pace_zone_times: {act.get('pace_zone_times')}")
            print(f"    icu_zone_times:  {act.get('icu_zone_times')}")
            print(f"    laps[0] zone sample: {act.get('laps', [{}])[0].get('zone_times') if act.get('laps') else 'n/a'}")
            print()

        # Extrair tempo por zona de ritmo
        # Intervals.icu retorna pace_zone_times como array de segundos,
        # índice 0 = Z1 (mais lento/recuperativo), índice 5 = Z6 (mais rápido/sprint)
        # OU pode ser o inverso — confirmado via [DEBUG] acima.
        #
        # Mapeamento atual (aguardando confirmação via debug):
        #   pzt[0] → z5_min (mais rápido → extremo no SISRUN)
        #   pzt[5] → z0_min (mais lento  → recuperação)
        pzt = act.get("pace_zone_times") or act.get("icu_zone_times") or []

        def zone_min(idx):
            """Converte segundos de zona para minutos."""
            try:
                secs = pzt[idx] if idx < len(pzt) else 0
                return round((secs or 0) / 60, 1)
            except Exception:
                return 0.0

        # Distância em km
        distance_km = round((act.get("distance") or 0) / 1000, 3)

        # Tempo total em segundos → hh:mm:ss
        elapsed = act.get("elapsed_time") or act.get("moving_time") or 0
        h, rem = divmod(elapsed, 3600)
        m, s = divmod(rem, 60)
        tempo_str = f"{int(h):02d}:{int(m):02d}:{int(s):02d}"

        # Pace médio em min/km
        if distance_km > 0 and elapsed > 0:
            pace_secs = elapsed / distance_km
            pm, ps = divmod(pace_secs, 60)
            pace_str = f"{int(pm)}:{int(ps):02d} min/km"
        else:
            pace_str = "—"

        # Data (YYYY-MM-DD → DD/MM/YYYY)
        raw_date = (act.get("start_date_local") or "")[:10]
        try:
            data_br = datetime.strptime(raw_date, "%Y-%m-%d").strftime("%d/%m/%Y")
        except Exception:
            data_br = raw_date

        # Mapeamento de zonas Intervals.icu → Sistema 3C
        # O Intervals.icu retorna pzt do MAIS LENTO (índice 0 = Z1 recuperação)
        # para o MAIS RÁPIDO (índice 5 = Z6 sprint/extremo).
        # Debug output abaixo confirma a ordem real da API.
        activities.append({
            "id":         act.get("id"),
            "nome":       act.get("name", "Corrida"),
            "data_iso":   raw_date,
            "data_br":    data_br,
            "distancia":  distance_km,
            "tempo":      tempo_str,
            "pace":       pace_str,
            "fc_media":   act.get("average_heartrate") or "—",
            "tss":        round(act.get("icu_training_load") or 0, 1),
            "z0_min":     zone_min(0),   # Z0 — recuperação  (pzt[0] = Z1 mais lento no ICU)
            "z1_min":     zone_min(1),   # Z1 — moderado     (pzt[1] = Z2)
            "z2_min":     zone_min(2),   # Z2 — ext. pesado  (pzt[2] = Z3)
            "z3_min":     zone_min(3),   # Z3 — limiar       (pzt[3] = Z4)
            "z4_min":     zone_min(4),   # Z4 — VO2max       (pzt[4] = Z5)
            "z5_min":     zone_min(5),   # Z5 — velocidade   (pzt[5] = Z6 mais rápido no ICU)
        })

    return activities


def fetch_wellness(athlete_id: str, api_key: str, start_date: str, end_date: str) -> dict:
    """
    Busca dados de wellness (CTL/ATL/TSB) por data.
    Retorna dict: { "YYYY-MM-DD": { ctl, atl, tsb } }
    """
    url = f"{BASE_URL}/athlete/{athlete_id}/wellness"
    params = {"oldest": start_date, "newest": end_date}
    resp = requests.get(url, headers=_auth(api_key), params=params, timeout=15)
    resp.raise_for_status()
    raw = resp.json()

    wellness = {}
    for entry in raw:
        date = entry.get("id", "")  # formato YYYY-MM-DD
        wellness[date] = {
            "ctl": round(entry.get("ctl") or 0, 1),
            "atl": round(entry.get("atl") or 0, 1),
            "tsb": round(entry.get("tsb") or 0, 1),
        }
    return wellness


# ─────────────────────────────────────────────
# GOOGLE SHEETS
# ─────────────────────────────────────────────

def get_gspread_client():
    """
    Retorna cliente gspread autenticado.
    Suporta:
      1. SERVICE_ACCOUNT_FILE env var → caminho para o .json
      2. GOOGLE_CREDENTIALS_JSON env var → conteúdo JSON como string (GitHub Actions)
    """
    creds_file = os.environ.get("SERVICE_ACCOUNT_FILE")
    creds_json = os.environ.get("GOOGLE_CREDENTIALS_JSON")

    if creds_file and Path(creds_file).exists():
        creds = Credentials.from_service_account_file(creds_file, scopes=SCOPES)
    elif creds_json:
        info = json.loads(creds_json)
        creds = Credentials.from_service_account_info(info, scopes=SCOPES)
    else:
        raise EnvironmentError(
            "Credenciais Google não encontradas.\n"
            "Configure SERVICE_ACCOUNT_FILE (caminho do .json) ou "
            "GOOGLE_CREDENTIALS_JSON (conteúdo JSON)."
        )

    return gspread.authorize(creds)


def get_worksheet(gc, sheet_id: str, tab_name: str):
    """Abre uma aba da planilha pelo nome."""
    sh = gc.open_by_key(sheet_id)
    try:
        return sh.worksheet(tab_name)
    except gspread.WorksheetNotFound:
        return None


def find_date_row(ws, date_br: str) -> int | None:
    """
    Procura a linha que tem a data (coluna A) igual a date_br (DD/MM/YYYY).
    Retorna o índice 1-based da linha, ou None se não encontrar.
    Col A = prescrição de data
    """
    col_a = ws.col_values(1)
    for i, cell_val in enumerate(col_a):
        if str(cell_val).strip().startswith(date_br):
            return i + 1   # 1-based
    return None


def write_execution_row(ws, row_idx: int, activity: dict, wellness_entry: dict):
    """
    Escreve os dados de execução nas colunas U-AI da linha row_idx.
    Formato compatível com Sistema 3C.
    """
    w = wellness_entry or {}
    updates = [
        (row_idx, EXEC_COLS["status"],    "FEITO ✓"),
        (row_idx, EXEC_COLS["data_real"], activity["data_br"]),
        (row_idx, EXEC_COLS["distancia"], activity["distancia"]),
        (row_idx, EXEC_COLS["tempo"],     activity["tempo"]),
        (row_idx, EXEC_COLS["pace"],      activity["pace"]),
        (row_idx, EXEC_COLS["fc_media"],  activity["fc_media"]),
        (row_idx, EXEC_COLS["tss"],       activity["tss"]),
        (row_idx, EXEC_COLS["ctl"],       w.get("ctl", "—")),
        (row_idx, EXEC_COLS["atl"],       w.get("atl", "—")),
        (row_idx, EXEC_COLS["tsb"],       w.get("tsb", "—")),
        (row_idx, EXEC_COLS["z0_min"],    activity["z0_min"]),
        (row_idx, EXEC_COLS["z1_min"],    activity["z1_min"]),
        (row_idx, EXEC_COLS["z2_min"],    activity["z2_min"]),
        (row_idx, EXEC_COLS["z3_min"],    activity["z3_min"]),
        (row_idx, EXEC_COLS["z4_min"],    activity["z4_min"]),
        (row_idx, EXEC_COLS["z5_min"],    activity["z5_min"]),
    ]

    # Batch update para economizar chamadas à API
    cell_list = []
    for row, col, val in updates:
        cell = gspread.Cell(row, col, val)
        cell_list.append(cell)

    ws.update_cells(cell_list, value_input_option="USER_ENTERED")


def ensure_headers(ws):
    """
    Garante que os cabeçalhos das colunas de execução existam na linha 4
    (mesma linha dos outros cabeçalhos).
    """
    headers_row = 4  # linha dos cabeçalhos na planilha
    existing = ws.row_values(headers_row)

    # Checar se já tem os headers
    if len(existing) >= EXEC_COLS["status"] and existing[EXEC_COLS["status"] - 1]:
        return  # já existem

    header_updates = [
        (headers_row, EXEC_COLS["status"],    "FEITO"),
        (headers_row, EXEC_COLS["data_real"], "Data real"),
        (headers_row, EXEC_COLS["distancia"], "Km reais"),
        (headers_row, EXEC_COLS["tempo"],     "Tempo real"),
        (headers_row, EXEC_COLS["pace"],      "Pace médio"),
        (headers_row, EXEC_COLS["fc_media"],  "FC média"),
        (headers_row, EXEC_COLS["tss"],       "TSS"),
        (headers_row, EXEC_COLS["ctl"],       "CTL (fitness)"),
        (headers_row, EXEC_COLS["atl"],       "ATL (fadiga)"),
        (headers_row, EXEC_COLS["tsb"],       "TSB (forma)"),
        (headers_row, EXEC_COLS["z0_min"],    "Z0 (min)"),
        (headers_row, EXEC_COLS["z1_min"],    "Z1 (min)"),
        (headers_row, EXEC_COLS["z2_min"],    "Z2 (min)"),
        (headers_row, EXEC_COLS["z3_min"],    "Z3 (min)"),
        (headers_row, EXEC_COLS["z4_min"],    "Z4 (min)"),
        (headers_row, EXEC_COLS["z5_min"],    "Z5 (min)"),
    ]

    cells = [gspread.Cell(r, c, v) for r, c, v in header_updates]
    ws.update_cells(cells, value_input_option="USER_ENTERED")
    print("  → Cabeçalhos de execução criados na linha 4.")


# ─────────────────────────────────────────────
# SYNC POR ATLETA
# ─────────────────────────────────────────────

def sync_athlete(gc, athlete_name: str, config: dict, start_date: str, end_date: str):
    """
    Sincroniza um atleta: puxa dados do Intervals.icu e grava no Google Sheets.
    """
    intervals_id = config.get("intervals_id")
    api_key = config.get("api_key")
    tab_name = config.get("tab_nome")  # nome exato da aba na planilha

    if not intervals_id or not api_key:
        print(f"  [SKIP] {athlete_name}: intervals_id ou api_key não configurados.")
        return

    if not tab_name:
        print(f"  [SKIP] {athlete_name}: tab_nome não configurado.")
        return

    print(f"\n{'─'*50}")
    print(f"Atleta: {athlete_name}")
    print(f"  Intervals ID: {intervals_id}")
    print(f"  Aba: {tab_name}")
    print(f"  Período: {start_date} → {end_date}")

    # 1. Buscar atividades e wellness
    try:
        activities = fetch_activities(intervals_id, api_key, start_date, end_date)
        wellness = fetch_wellness(intervals_id, api_key, start_date, end_date)
        print(f"  → {len(activities)} atividade(s) encontrada(s) no Intervals.icu")
    except requests.HTTPError as e:
        print(f"  [ERRO] API Intervals.icu: {e}")
        return
    except Exception as e:
        print(f"  [ERRO] Falha ao buscar dados: {e}")
        return

    if not activities:
        print("  Nenhuma atividade no período — pulando.")
        return

    # 2. Abrir aba do atleta no Sheets
    ws = get_worksheet(gc, SHEET_ID, tab_name)
    if ws is None:
        print(f"  [ERRO] Aba '{tab_name}' não encontrada na planilha.")
        return

    # 3. Garantir cabeçalhos
    ensure_headers(ws)

    # 4. Para cada atividade, encontrar a linha pela data e escrever execução
    matched = 0
    unmatched = []

    for act in activities:
        row_idx = find_date_row(ws, act["data_br"])
        if row_idx:
            wellness_day = wellness.get(act["data_iso"], {})
            write_execution_row(ws, row_idx, act, wellness_day)
            print(f"  ✓ {act['data_br']} → linha {row_idx}: {act['distancia']}km, {act['pace']}, CTL={wellness_day.get('ctl','—')}")
            matched += 1
        else:
            unmatched.append(act)

    # 5. Atividades sem match de data = avulsas (não prescritas)
    if unmatched:
        print(f"\n  Atividades AVULSAS (sem prescrição correspondente):")
        for act in unmatched:
            print(f"    • {act['data_br']}: {act['nome']} — {act['distancia']}km, {act['pace']}")

    print(f"\n  Resumo: {matched} prescrições atualizadas, {len(unmatched)} avulsas.")


# ─────────────────────────────────────────────
# MAIN
# ─────────────────────────────────────────────

def main():
    parser = argparse.ArgumentParser(description="Sync Intervals.icu → Sistema 3C Google Sheets")
    parser.add_argument("--atleta", type=str, help="Nome do atleta (conforme atletas_intervals.json)")
    parser.add_argument("--dias", type=int, default=DIAS_PADRAO, help="Dias para trás (padrão: 14)")
    args = parser.parse_args()

    # Período
    end_date = datetime.today().strftime("%Y-%m-%d")
    start_date = (datetime.today() - timedelta(days=args.dias)).strftime("%Y-%m-%d")

    # Carregar config dos atletas
    if not ATHLETES_CONFIG.exists():
        print(f"Arquivo de configuração não encontrado: {ATHLETES_CONFIG}")
        print("Crie o arquivo atletas_intervals.json com os dados dos atletas.")
        sys.exit(1)

    with open(ATHLETES_CONFIG, encoding="utf-8") as f:
        athletes = json.load(f)

    # Filtrar atleta específico se solicitado
    if args.atleta:
        if args.atleta not in athletes:
            print(f"Atleta '{args.atleta}' não encontrado em atletas_intervals.json.")
            sys.exit(1)
        athletes = {args.atleta: athletes[args.atleta]}

    print(f"Sistema 3C × Intervals.icu Sync")
    print(f"Período: {start_date} → {end_date} ({args.dias} dias)")
    print(f"Atletas: {len(athletes)}")

    # Conectar ao Google Sheets
    try:
        gc = get_gspread_client()
        print("Google Sheets: conectado ✓")
    except EnvironmentError as e:
        print(f"\n[ERRO] {e}")
        sys.exit(1)

    # Sincronizar cada atleta
    for name, config in athletes.items():
        sync_athlete(gc, name, config, start_date, end_date)

    print(f"\n{'='*50}")
    print("Sync concluído!")


if __name__ == "__main__":
    main()
