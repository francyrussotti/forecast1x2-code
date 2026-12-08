# forecast1x2 — note per Claude Code

Previsioni 1X2 (Dixon-Coles + Elo + xG) per Serie A, Premier, Liga, Bundesliga, Ligue 1, con backtest walk-forward e dashboard Streamlit. Dettagli completi su modello, dati e risultati in `README.md`.

## Ambiente
- Python 3.9.6 in `.venv` (l'unico disponibile sul Mac): usa sempre `.venv/bin/python`, mai `python3` di sistema.
- Pacchetto installato in modalità editable da `src/forecast1x2` (`pip install -e .`).
- Dipendenze in `requirements.txt` (versioni bloccate per la compatibilità con 3.9).

## Comandi
```bash
.venv/bin/python -m pytest                       # test (~2 s)
.venv/bin/python -m forecast1x2 aggiorna         # update-data + predict
.venv/bin/python -m forecast1x2 backtest         # ~4 min
.venv/bin/python -m forecast1x2 consigli-backtest   # storico della regola over/under (~10 s)
.venv/bin/streamlit run app/dashboard.py --server.address localhost
```
Per l'anteprima nel browser integrato c'è la configurazione `dashboard-progetto` in `.claude/launch.json` (porta 8502).

## Struttura
- `src/forecast1x2/`: `data.py` (download e normalizzazione), `model.py` (Dixon-Coles), `elo.py`, `xg.py`, `evaluation.py` (backtest), `auto.py` (aggiornamento automatico), `tips.py` (registro dei consigli in prova over/under), `markets.py` (quote giuste di 181 mercati sul risultato, dalle quote di mercato), `__main__.py` (CLI).
- `oddspapi.py`: quote Planetwin365 da OddsPapi (chiave in `ODDSPAPI_API_KEY` o `~/.config/forecast1x2/oddspapi_key`, mai nel progetto). Planetwin365 su tutti i campionati e, dal 18/11/2026, bet365 solo sulle 5 prime divisioni (i due conti dell utente; il sito usa per default la quota migliore tra i due) (`ACTIVE`, `TOP_ONLY`: 3 request a scarico); scarica 24 e 3 ore prima delle partite (`odds_due`: almeno 3 ore tra due scarichi, spesa al passo del mese, tetto di 200 richieste): nei test usa sempre un finto `get`, mai la rete.
- `apify_odds.py`: quote di mercato del giorno da Apify (`APIFY_TOKEN`), preferite a football-data in `fair_odds.csv` (`odds_source`); tetto 4 $ al mese in `data/apify_state.json`; nei test sempre un finto `post`, mai la rete.
- `sofascore.py`: formazioni probabili e indisponibili da Sofascore via Apify, solo raccolta (`data/absences/sofascore_*.csv`), tetto 1,5 $ al mese.
- `absences.py`: raccolta delle assenze da Fantacalcio.it (workflow `assenze.yml`, solo istantanee in `data/absences/`, solo in aggiunta; il modello non le usa finché non passa il test descritto nel README, sezione «Assenze»). Il consigliere le usa solo per togliere le partite con un titolare (regola `assenze-v2`, formazione tipo dalle presenze) assente annunciato dopo le quote (`advisor.late_absences`): nessun peso nel modello. Dati di terzi: mai nel repository pubblico.
- `tracking.py`: registro dei consigli (giocate e schedine) con esito e CLV, in `data/tips/picks_register.csv` e `slips_register.csv`; solo in aggiunta, non modificarlo a mano. Dal 17/11/2026 anche `clv_power` (margine tolto col metodo power, `markets.devig_power`, senza correzione del 1X2): è il CLV mostrato nei riepiloghi; `clv` proporzionale resta com'era. Dal 20/11/2026 le giocate si registrano una seconda volta 3 ore prima (tipi «… (3 ore prima)» e «… (Planetwin365, 3 ore prima)»), solo con quote scaricate entro 4 ore dal calcio d'inizio (`tracking.late_odds`); la registrazione delle 24 ore resta com'era.
- `advisor.py`: giocata più probabile per partita e schedine; regole (quote 1,20-2,50, costo ≤ 6%, 2-3 partite consigliate, quadrupla/cinquina e sistemi 2/3-3/4 con avviso, niente due esiti della stessa partita) motivate dallo storico nel README, sezione «Schedina consigliata». Dal 21/11/2026 ogni multipla e ogni sistema usano un solo bookmaker (`best_multiple` cerca bookmaker per bookmaker su `value_table(best=False)` e tiene la migliore); le singole restano alla quota migliore tra i conti.
- Nuovi mercati in `markets.py`: aggiungili a `_build_markets()` come funzione dei gol, così la stessa funzione dà probabilità ed esito, e rilancia `quote-giuste-verifica`.
- `shadow.py` + `data/tips/shadow_register.csv`: controllo in avanti della regola `tiri-v1` (tiri come xG), solo in aggiunta; coefficienti, peso e regola di decisione congelati (README). `python -m forecast1x2 verifica-tiri` per l'esito. Formule per esteso in `docs/FORMULE.md`.
- `mybets.py` + `data/tips/mie_giocate.csv`: giocate reali dell'utente (le aggiunge lui, o io su sua indicazione); `python -m forecast1x2 mie-giocate`.
- `notify.py`: notifiche del sito (Web Push, RFC 8291/8292 con `cryptography`, nessuna libreria in più) a ogni scarico nuovo di `bookmaker_odds.csv` (`notifica-quote`, ultimo passo di `aggiorna.yml`); chiave privata solo nel segreto `VAPID_PRIVATE_KEY`; il telefono si iscrive dalla scheda Info (sito sulla Home, `sw.js`) e il codice va in `data/push/subscriptions.json` con `notifiche-aggiungi CODICE` (lo aggiungo io su indicazione dell'utente); stato in `data/push/state.json`; iscrizioni 404/410 tolte. Testo: numero di partite e la prima, nessuna quota. Nei test sempre un finto `post`.
- Sito statico tra un aggiornamento e l'altro: la pagina (`prune()` in `site_template.html`) toglie con l'orologio del telefono partite, schedine, alternative e sistemi con una partita già iniziata (al posto della schedina tolta sale la prima alternativa ancora valida) e ricarica `data.json` quando l'app torna in primo piano (dopo 5 minuti).
- Scheda «Partite» del sito: interruttore «Con quote» / «Calendario» (`f1x2-mview`, filtro campionato `f1x2-cal-lg`); il calendario (`site.calendar_data`) mostra le partite dei prossimi 14 giorni dei 5 campionati da `fixtures.csv`, con l'1X2 del modello dove `predictions.csv` lo ha, più le partite con quote (anche seconde divisioni), che aprono il dettaglio.
- Scheda «Survival» del sito (`site.survivor_data`): Serie A, prossima giornata, probabilità di vittoria di ogni squadra (quote se ci sono, altrimenti modello), ordinate; le squadre già scelte dall'utente escluse fino a fine stagione. Scelte: toccate sul sito (salvate sul dispositivo, `f1x2-surv`) + registro durevole `data/tips/squadra_giornata.csv` (season,round,team,date; lo aggiorno io su indicazione dell'utente; vince sul dispositivo per la stessa giornata). Piano: `model.predict_all` scrive anche `outputs/stagione_I1.csv` (ensemble per tutte le partite rimaste); la pagina risolve l'assegnazione «una squadra diversa per giornata» (algoritmo ungherese, stessa soluzione di `site.survivor_plan`) sulle prossime 8 giornate (5/8/12 o «tutte», fino a usare ogni squadra disponibile, a scelta), giornata corrente dalle quote, le altre dal modello, e mostra quanto costa scegliere un'altra squadra. Avviso se un titolare è dato assente dopo le quote (`advisor.late_absences`).
- Scheda «Strategia» del sito (`site.strategy_data`): regole (solo singole/doppie, quota più alta, puntata fissa, budget mensile); impostazioni dell utente: 20 € al mese, 1 schedina a settimana da 5 € (modificabili, salvate sul dispositivo, `f1x2-strat`); «schedina della settimana» = la meno cara tra doppia ≥ 2,00 e singola ≥ 1,50 delle Schedine (obiettivo valore), con «L ho giocata» sul dispositivo (`f1x2-strat-played`), costo di ogni bookmaker dalla prova `pinnacle-v1` (`outputs/pinnacle_v1.json`, CLV di tutte le quote 3 ore prima), giocate reali del mese da `data/tips/mie_giocate.csv` (mybets) con perdita attesa e CLV, e controllo delle promozioni (quota maggiorata anche su multipla contro la quota giusta; «conviene» da +3%).
- Scheda «Modello» del sito (`site.model_data`): spiega Dixon-Coles + Elo + ensemble e i 181 mercati dalle quote, in forma generale (uguale per ogni partita, nessun esempio per singola partita), con i parametri di `outputs/meta.json` e `markets_params.json` e il backtest di `backtest_metrics.csv`. Solo lettura da `outputs/`.
- `data/regole/`: regole scritte prima dei test (derby: bozza da confermare, poi congelata come `derby-v1`; `meteo-v1`: provata e scartata; `pinnacle-v1`: provata, nessun avviso, README «Planetwin365 contro Pinnacle»). `quote_storiche.py`: storico OddsPapi (`/v4/historical-odds` gratuito, 5 s a chiamata) via workflow `storico-quote.yml`, dati in `data/raw/oddspapi_storico/`.
- Cicli automatici (README, «Cicli automatici»): `decisioni.py` + `data/regole/decisioni.json` (decisioni una volta sola; `tiri-v1` controllata a ogni `auto`, se adottata `predict_all` usa i tiri), `ricalibrazione.py` (`ricalibra`, `--prova`; workflow `ricalibrazione.yml` ogni 15 luglio, adotta solo con −0,0005 sull'ultima stagione conclusa), `quote_storiche.download_window` (`costo-bookmaker-trimestre`; workflow `costo-trimestrale.yml` ogni 3 mesi). Strategia: anche cassa (`f1x2-cassa`) e calcolatore dei bonus (`f1x2-bonus`) sul dispositivo.
- `weather.py` + `data/stadi.csv`: meteo Meteostat all'ora di ogni partita (`meteo-storico`, `data/raw/meteo/partite_meteo.csv`, cache delle stazioni fuori da git) e prova `verifica-meteo`. Regola `meteo-v1` scartata il 17/11/2026 (README, sezione «Meteo»): il meteo non entra né nel modello né nel sito.
- `data/tips/ou_register.csv`: registro dei consigli in prova, solo in aggiunta. Non modificarlo a mano e non cambiare la regola `ou25-v1` guardando i risultati: una regola nuova va in una versione nuova.
- `app/dashboard.py`: legge solo da `outputs/`, non rifà le stime.
- `data/raw/`: CSV football-data e JSON di calendari/xG scaricati. `data/team_names.csv`: mappatura dei nomi delle squadre per fonte.
- `outputs/`: previsioni, rating, iperparametri e risultati del backtest.
- File `.command`: launcher con doppio clic per l'utente (installazione, dashboard, launchd ogni 30 min con etichetta `com.forecast1x2.auto`).

## Repository
- `francyrussotti/forecast1x2`: **privato**, con codice, dati, automazione (GitHub Actions) e dashboard (Streamlit). Deve restare privato: contiene dati di terzi (quote OddsPapi, xG Sportmonks) che non si possono ridistribuire.
- `francyrussotti/forecast1x2-code`: **pubblico**, solo codice sul ramo `main`; il ramo `gh-pages` contiene il sito cifrato (https://francyrussotti.github.io/forecast1x2-code/), che l'automazione ricostruisce con `python -m forecast1x2 sito` e la password del segreto SITE_PASSWORD. Si aggiorna con `.venv/bin/python scripts/pubblica_codice.py` (con `--prova` per vedere prima cosa cambierebbe), che copia i percorsi in `INCLUDE` e blocca la pubblicazione se trova dati, chiavi, email o percorsi personali. Non fare push diretti sul repository pubblico.

## Regole
- Il token Sportmonks sta in `~/.config/forecast1x2/sportmonks_token` (o `SPORTMONKS_API_TOKEN`): non copiarlo mai nel progetto.
- Niente leakage: nel backtest si stima solo con partite anteriori alla settimana prevista.
- Un candidato nuovo per il modello si tiene solo se migliora la log-loss dell'ensemble di almeno 0,0005 sulle stagioni di calibrazione.
- Le previsioni non sono consigli di scommessa: l'avviso nella dashboard resta.
- Documentazione e messaggi all'utente in italiano.
