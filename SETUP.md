# Setup: Intervals.icu → Sistema 3C (Google Sheets)

## O que este sistema faz

Todo dia às 7h, um script Python puxa automaticamente os treinos realizados de cada atleta
no Intervals.icu e grava na planilha `treinos_completos` no Google Sheets, adicionando:

| Coluna | Dado |
|--------|------|
| U — FEITO | Status: FEITO ✓ |
| V — Data real | Data que o atleta treinou |
| W — Km reais | Distância executada |
| X — Tempo real | hh:mm:ss |
| Y — Pace médio | min/km |
| Z — FC média | bpm |
| AA — TSS | Training Stress Score |
| AB — CTL | Fitness (forma acumulada) |
| AC — ATL | Fadiga (carga recente) |
| AD — TSB | Forma = CTL − ATL |
| AE–AI — Z1 a Z5 | Minutos em cada zona de esforço |

---

## PASSO 1 — Criar credenciais Google (Service Account)

### 1.1. Criar projeto no Google Cloud

1. Acesse: https://console.cloud.google.com/
2. Clique em **Selecionar projeto → Novo projeto**
3. Nome: `sistema3c-sync` → Criar

### 1.2. Habilitar a Google Sheets API

1. No menu lateral: **APIs e Serviços → Biblioteca**
2. Busque `Google Sheets API` → Clique → **Ativar**
3. Busque `Google Drive API` → Clique → **Ativar**

### 1.3. Criar Service Account

1. Menu lateral: **APIs e Serviços → Credenciais**
2. Clique em **+ Criar Credenciais → Conta de serviço**
3. Nome: `sistema3c-sync` → Criar e continuar → Concluído
4. Na lista de contas de serviço, clique na que foi criada
5. Aba **Chaves → Adicionar chave → Criar nova chave → JSON → Criar**
6. Um arquivo `.json` será baixado — **guarde com segurança!**
7. Anote o **email da conta de serviço** (ex: `sistema3c-sync@projeto.iam.gserviceaccount.com`)

### 1.4. Compartilhar a planilha com a Service Account

1. Abra a planilha `treinos_completos` no Google Sheets
2. Clique em **Compartilhar** (canto superior direito)
3. Cole o **email da conta de serviço** no campo
4. Permissão: **Editor**
5. Clique em **Enviar** (pode ignorar o aviso de email externo)

---

## PASSO 2 — Configurar o script localmente

### 2.1. Instalar dependências

```bash
pip install gspread google-auth requests
```

### 2.2. Configurar credenciais

Salve o arquivo `.json` baixado (ex: `credenciais_google.json`) na pasta `intervals_sync/`.

Defina a variável de ambiente:
```bash
export SERVICE_ACCOUNT_FILE="/caminho/para/credenciais_google.json"
```

Ou adicione ao `.env` (não commitar no git!):
```
SERVICE_ACCOUNT_FILE=/Users/gian/Sistema3C/intervals_sync/credenciais_google.json
```

### 2.3. Configurar atletas

Edite `atletas_intervals.json` adicionando cada atleta:

```json
{
  "Gian": {
    "intervals_id": "i558275",
    "api_key": "SUA_API_KEY_AQUI",
    "tab_nome": "Nome Exato Da Aba",
    "ativo": true
  },
  "Alexia Viana da Rosa": {
    "intervals_id": "i999999",
    "api_key": "api_key_da_alexia",
    "tab_nome": "Alexia Viana da Rosa",
    "ativo": true
  }
}
```

**Como obter o ID e API Key de cada atleta:**
- Atleta acessa: Intervals.icu → ícone de perfil → Configurações → role até "Configurações de Desenvolvedor"
- Copiar: Athlete ID e API Key
- Enviar para o treinador para adicionar ao `atletas_intervals.json`

### 2.4. Rodar o script

```bash
# Sync de todos os atletas (últimos 14 dias)
python intervals_sync.py

# Só um atleta
python intervals_sync.py --atleta "Alexia Viana da Rosa"

# Janela maior (30 dias)
python intervals_sync.py --dias 30
```

---

## PASSO 3 — Automatizar com GitHub Actions

Para rodar automaticamente todo dia às 7h sem depender do seu computador:

### 3.1. Criar repositório privado no GitHub

1. Acesse: https://github.com/new
2. Nome: `sistema3c-sync` (privado)
3. Clone localmente e copie a pasta `intervals_sync/` para dentro

### 3.2. Adicionar o secret das credenciais Google

1. No repositório GitHub: **Settings → Secrets and variables → Actions**
2. Clique em **New repository secret**
3. Nome: `GOOGLE_CREDENTIALS_JSON`
4. Valor: **cole o conteúdo inteiro do arquivo `.json`** da service account
5. Salvar

### 3.3. Push do código

```bash
git add .
git commit -m "Setup sync Intervals.icu → Sistema 3C"
git push
```

O workflow `.github/workflows/sync_intervals.yml` será reconhecido automaticamente
e começará a rodar todo dia às 7h (horário de Brasília).

### 3.4. Executar manualmente (qualquer hora)

No GitHub: **Actions → Sync Intervals.icu → Sistema 3C → Run workflow**

---

## PASSO 4 — Onboarding dos atletas no Intervals.icu

Para que os dados de um atleta apareçam automaticamente:

1. Atleta cria conta gratuita em https://intervals.icu
2. Conecta Garmin, Strava ou Apple Watch (Configurações → Integrações)
3. Envia para o treinador: Athlete ID + API Key
4. Treinador adiciona em `atletas_intervals.json`

**Frequência de atualização**: Intervals.icu sincroniza com Garmin/Strava em tempo real.
O script da 3C puxa todo dia de manhã para consolidar na planilha.

---

## Fluxo completo de dados

```
Garmin / Strava / Apple Watch
         ↓ (sync automático)
    Intervals.icu
         ↓ (API REST — diariamente às 7h)
  intervals_sync.py (GitHub Actions)
         ↓ (gspread)
  treinos_completos (Google Sheets)
    colunas U–AI por atleta
         ↓ (Cowork / Claude)
  Análise ACWR, conferência, prescrição
```

---

## Dados que o Intervals.icu fornece (vs SISRUN)

| Dado | SISRUN | Intervals.icu |
|------|--------|---------------|
| Distância, tempo, pace | ✓ | ✓ |
| FC média | ✓ | ✓ |
| Zonas de esforço (tempo) | ✗ | ✓ (Z1–Z5) |
| TSS (carga de treino) | ✗ | ✓ |
| CTL — Fitness acumulado | ✗ | ✓ |
| ATL — Fadiga recente | ✗ | ✓ |
| TSB — Forma atual | ✗ | ✓ |
| PSE (percepção esforço) | ✓ | Parcial* |
| Comentários do atleta | ✓ | ✓ |

*PSE pode ser adicionada pelo atleta em Intervals.icu manualmente ou via integração.
