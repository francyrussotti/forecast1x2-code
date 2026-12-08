"""CLI: python -m forecast1x2 {aggiorna,auto,update-data,predict,backtest,consigli-backtest,assenze}"""
import argparse
import sys

from .data import DataError, pipeline_lock


def main(argv=None):
    p = argparse.ArgumentParser(prog="forecast1x2")
    sub = p.add_subparsers(dest="cmd", required=True)
    up = sub.add_parser("update-data", help="scarica e normalizza risultati, quote e calendari")
    up.add_argument("--force", action="store_true", help="riscarica anche le stagioni chiuse")
    sub.add_parser("predict", help="previsioni della prossima giornata in outputs/")
    sub.add_parser("backtest", help="calibra gli iperparametri e lancia il backtest walk-forward")
    sub.add_parser("aggiorna", help="update-data + predict: il comando da usare prima di ogni giornata")
    sub.add_parser("auto", help="aggiorna solo se è passato un evento partita (per l'esecuzione pianificata)")
    sub.add_parser("consigli-backtest", help="verifica storica della regola dei consigli in prova (over/under)")
    sub.add_parser("quote-giuste-verifica", help="stima i parametri e verifica sullo storico le quote giuste dei mercati")
    sub.add_parser("quote-planetwin", help="scarica subito le quote Planetwin365 da OddsPapi (serve la chiave)")
    sub.add_parser("assenze", help="salva l'istantanea di infortunati, squalificati e diffidati da Fantacalcio.it (solo raccolta)")
    sub.add_parser("quote-mercato", help="quote di mercato del giorno da Apify, poi ricalcola le quote giuste")
    sub.add_parser("mie-giocate", help="esito, guadagno e CLV delle giocate in data/tips/mie_giocate.csv")
    sub.add_parser("verifica-tiri", help="esito del controllo in avanti della regola tiri-v1 (sola lettura)")
    sub.add_parser("sito", help="costruisce in site/ il sito cifrato per GitHub Pages (serve SITE_PASSWORD)")
    sub.add_parser("meteo-storico", help="meteo Meteostat all'ora di ogni partita dal 2019/20 (data/raw/meteo/)")
    sub.add_parser("verifica-meteo", help="prova della regola meteo-v1: il meteo migliora le probabilità delle quote?")
    sub.add_parser("quote-storiche-scarica", help="storico OddsPapi di Pinnacle, Planetwin365 e Bet365 (serve la chiave, ~2 ore)")
    sub.add_parser("costo-bookmaker-scarica", help="storico OddsPapi dei bookmaker italiani sul campione (serve la chiave)")
    rc = sub.add_parser("ricalibra", help="ricalibrazione di stagione: adotta i nuovi parametri solo se migliorano")
    rc.add_argument("--prova", action="store_true", help="stima e verifica senza cambiare nulla")
    sub.add_parser("costo-bookmaker-trimestre", help="costo dei bookmaker sugli ultimi 90 giorni (serve la chiave; ogni 3 mesi)")
    sub.add_parser("costo-bookmaker", help="quanto costa giocare su ogni bookmaker e sulle combinazioni di conti")
    sub.add_parser("verifica-pinnacle", help="prova della regola pinnacle-v1: Planetwin365 batte Pinnacle? (sola lettura)")
    sub.add_parser("notifica-quote", help="notifica ai telefoni iscritti se ci sono quote nuove (serve VAPID_PRIVATE_KEY)")
    na = sub.add_parser("notifiche-aggiungi", help="iscrive un telefono alle notifiche col codice mostrato dal sito")
    na.add_argument("codice")
    sub.add_parser("notifiche-chiave", help="crea una chiave VAPID nuova per il segreto VAPID_PRIVATE_KEY")
    args = p.parse_args(argv)

    if args.cmd == "quote-storiche-scarica":
        from .oddspapi import get_key
        from .quote_storiche import download
        key = get_key()
        if not key:
            raise SystemExit("manca la chiave OddsPapi (ODDSPAPI_API_KEY)")
        download(key)
        return 0
    if args.cmd == "costo-bookmaker-scarica":
        from .oddspapi import get_key
        from .quote_storiche import download_books
        key = get_key()
        if not key:
            raise SystemExit("manca la chiave OddsPapi (ODDSPAPI_API_KEY)")
        download_books(key)
        return 0
    if args.cmd == "ricalibra":
        import json
        from .ricalibrazione import run
        print(json.dumps(run(apply=not args.prova), indent=1, ensure_ascii=False))
        return 0
    if args.cmd == "costo-bookmaker-trimestre":
        from .oddspapi import get_key
        from .quote_storiche import download_window
        key = get_key()
        if not key:
            raise SystemExit("manca la chiave OddsPapi (ODDSPAPI_API_KEY)")
        download_window(key)
        return 0
    if args.cmd == "costo-bookmaker":
        from .quote_storiche import book_costs, costs_report
        print(costs_report(book_costs()))
        return 0
    if args.cmd == "verifica-pinnacle":
        from .quote_storiche import report, run_test
        print(report(run_test()))
        return 0
    if args.cmd == "meteo-storico":
        from .weather import build_match_weather
        build_match_weather()
        return 0
    if args.cmd == "verifica-meteo":
        from .weather import report, run_test
        print(report(run_test()))
        return 0
    if args.cmd == "mie-giocate":   # sola lettura
        from .mybets import report
        print(report())
        return 0
    if args.cmd == "verifica-tiri":   # sola lettura
        import json
        from .data import load_matches
        from .shadow import evaluate, load_register
        print(json.dumps(evaluate(load_register(), load_matches()), indent=1))
        return 0
    if args.cmd == "assenze":   # non tocca dati e previsioni: niente blocco della pipeline
        from .absences import run_collect
        try:
            return run_collect()
        except DataError as e:
            print(f"ERRORE: {e}", file=sys.stderr)
            return 1
    if args.cmd == "notifica-quote":   # never blocks the update: problems are only printed
        from .notify import notify_new_odds
        try:
            print(notify_new_odds())
        except Exception as e:   # noqa: BLE001
            print(f"notifiche: non inviate ({type(e).__name__}: {e})")
        return 0
    if args.cmd == "notifiche-aggiungi":
        from .notify import add_subscription
        try:
            print(add_subscription(args.codice))
        except DataError as e:
            print(f"ERRORE: {e}", file=sys.stderr)
            return 1
        return 0
    if args.cmd == "notifiche-chiave":
        from .notify import new_private_key
        print(new_private_key())
        return 0
    if args.cmd == "auto":
        from .auto import run_auto
        return run_auto()
    try:
        with pipeline_lock():
            if args.cmd == "update-data":
                from .data import update_data
                update_data(force=args.force)
            elif args.cmd == "predict":
                from .model import predict_all
                predict_all()
            elif args.cmd == "aggiorna":
                from .data import update_data
                from .model import predict_all
                update_data()
                predict_all()
            elif args.cmd == "backtest":
                from .evaluation import run_backtest
                run_backtest()
            elif args.cmd == "consigli-backtest":
                from .tips import run_rule_backtest
                run_rule_backtest()
            elif args.cmd == "quote-giuste-verifica":
                from .markets import run_calibration
                run_calibration()
            elif args.cmd == "sito":
                from .site import build_site
                build_site()
            elif args.cmd == "quote-mercato":
                from .apify_odds import update_market_odds
                from .markets import update_fair_odds
                for w in update_market_odds() + update_fair_odds():
                    print(f"ATTENZIONE: {w}")
            elif args.cmd == "quote-planetwin":
                from .oddspapi import update_bookmaker_odds
                for w in update_bookmaker_odds(force=True):
                    print(f"ATTENZIONE: {w}")
    except DataError as e:
        print(f"ERRORE: {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
