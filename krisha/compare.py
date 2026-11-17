"""Сравнение моделей ИИ на одной и той же выборке квартир.

Кандидаты (провайдер + модель) перечислены в config.yaml, блок compare. Каждый кандидат
отвечает на те же запросы, что и рабочие этапы:
  vision  — оценка фото (те же коллажи и тот же текст);
  analyst — вердикт по тем же цифрам. На вход всем аналитикам идёт одна и та же оценка
            фото из рабочей таблицы vision, чтобы сравнивались только аналитики.

Ответы кладутся в отдельную таблицу compare_runs и не трогают рабочие таблицы.
Рабочая оценка фото (таблица vision) показывается в сравнении как ещё один участник.
Можно прерывать и продолжать: готовые ответы не запрашиваются повторно.

Правильного ответа заранее нет, поэтому качество меряется двумя способами:
  - отклонение от «мнения большинства» (медиана уровня отделки, самый частый вердикт);
  - глазами: в отчёте по каждой квартире коллажи фото и ответы всех моделей рядом,
    сначала квартиры, где модели разошлись сильнее всего.
"""
import html
import json
import os
import statistics
import threading
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

from . import analyst, vision
from .db import load_flats
from .llm import ask, env_key, LLMError, LLMUnavailable

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS compare_sample (
    listing_id INTEGER PRIMARY KEY
);
CREATE TABLE IF NOT EXISTS compare_runs (
    stage      TEXT,      -- vision / analyst
    candidate  TEXT,      -- имя кандидата из config.yaml
    model      TEXT,
    listing_id INTEGER,
    created_at TEXT,
    seconds    REAL,      -- сколько ждали ответа
    error      TEXT,      -- пусто, если ответ получен
    answer     TEXT,      -- ответ в JSON
    PRIMARY KEY (stage, candidate, listing_id)
);
"""
MAIN = "рабочая"           # так в сравнении подписана рабочая оценка из таблиц vision / analyst
STAGES = ("vision", "analyst")


def _sample(con, n, log):
    """Выборка квартир для сравнения. Сохраняется в базе, чтобы все модели видели одни и те же.

    Берём квартиры с готовой рабочей оценкой фото, равномерно по уровням отделки,
    чтобы в выборку попали и черновые, и «бабушкины», и с хорошим ремонтом.
    """
    ids = [r[0] for r in con.execute("SELECT listing_id FROM compare_sample ORDER BY listing_id")]
    if ids:
        return ids
    rows = con.execute(
        "SELECT v.listing_id FROM vision v JOIN benefit b ON b.listing_id = v.listing_id "
        "JOIN metrics m ON m.listing_id = v.listing_id "
        "WHERE m.is_primary = 1 ORDER BY v.finish_level, v.listing_id").fetchall()
    if not rows:
        return []
    step = max(len(rows) / n, 1)
    ids = sorted({rows[int(i * step)][0] for i in range(min(n, len(rows)))})
    con.executemany("INSERT INTO compare_sample VALUES (?)", [(i,) for i in ids])
    con.commit()
    log(f"Новая выборка для сравнения: {len(ids)} квартир")
    return ids


def reset(con, log=print):
    """Забыть выборку: при следующем запуске будет собрана новая. Ответы моделей остаются."""
    con.executescript(SCHEMA_SQL)
    con.execute("DELETE FROM compare_sample")
    con.commit()
    log("Выборка для сравнения очищена.")


def run(cfg, con, root, stages=STAGES, n=None, log=print):
    """Прогоняет всех кандидатов по выборке. Кандидаты работают одновременно, каждый в своих потоках."""
    con.executescript(SCHEMA_SQL)
    ccfg = cfg.get("compare") or {}
    ids = _sample(con, n or ccfg.get("sample", 20), log)
    if not ids:
        log("Нет квартир с рабочей оценкой фото — сначала запустите vision.")
        return
    flats = {f["id"]: f for f in load_flats(con)}

    # Всё, что читает базу и пишет файлы (коллажи), готовим заранее в главном потоке.
    inputs = {}
    for id_ in ids:
        r = con.execute("SELECT * FROM listings WHERE id = ?", (id_,)).fetchone()
        photos = vision.photo_paths(con, root, id_)
        sheets = vision.make_sheets(photos, photos[0].parent / "sheets") if photos else []
        inputs[("vision", id_)] = (vision.vision_prompt(r), sheets, vision.ANSWER_SCHEMA)
        inputs[("analyst", id_)] = (analyst.build_prompt(con, flats[id_])[1], [], analyst.ANSWER_SCHEMA)

    def work(name, stage_cfg, stage, id_, stop):
        """Один запрос. В базу не пишет."""
        if stop.is_set():
            return name, stage_cfg, stage, id_, 0, None, "остановлено"
        prompt, images, schema = inputs[(stage, id_)]
        t0 = time.time()
        try:
            answer = ask(stage_cfg, prompt, images, schema)
            return name, stage_cfg, stage, id_, time.time() - t0, answer, None
        except LLMUnavailable as e:
            stop.set()
            return name, stage_cfg, stage, id_, time.time() - t0, None, f"СТОП: {e}"
        except LLMError as e:
            return name, stage_cfg, stage, id_, time.time() - t0, None, str(e)[:300]
        except Exception as e:                    # ошибка в настройках кандидата не должна валить остальных
            return name, stage_cfg, stage, id_, time.time() - t0, None, f"{type(e).__name__}: {e}"[:300]

    jobs, pools = [], []
    for name, stage_cfg in (ccfg.get("candidates") or {}).items():
        key_env = stage_cfg.get("api_key_env")
        if key_env and not env_key(key_env):
            log(f"  {name}: пропускаю — не задана переменная окружения {key_env}")
            continue
        stop = threading.Event()
        pool = ThreadPoolExecutor(max_workers=stage_cfg.get("threads", 1))
        pools.append(pool)
        count = 0
        for stage in stages:
            if stage not in stage_cfg.get("stages", STAGES):
                continue
            done = {r[0] for r in con.execute(
                "SELECT listing_id FROM compare_runs WHERE stage = ? AND candidate = ? AND model = ? "
                "AND error IS NULL", (stage, name, stage_cfg.get("model")))}
            for id_ in ids:
                if id_ not in done:
                    jobs.append(pool.submit(work, name, stage_cfg, stage, id_, stop))
                    count += 1
        log(f"  {name} ({stage_cfg.get('model')}): запросов {count}")

    for job in as_completed(jobs):
        name, stage_cfg, stage, id_, sec, answer, error = job.result()
        if error == "остановлено":
            continue
        con.execute("INSERT OR REPLACE INTO compare_runs VALUES (?,?,?,?,datetime('now','localtime'),?,?,?)",
                    (stage, name, stage_cfg.get("model"), id_, round(sec, 1), error,
                     json.dumps(answer, ensure_ascii=False) if answer else None))
        con.commit()
        if error:
            log(f"  {name} {stage} {id_}: {error}")
        else:
            short = (f"отделка {answer['finish_level']}" if stage == "vision"
                     else f"{answer['verdict']}")
            log(f"  {name} {stage} {id_}: {short} ({sec:.0f} с)")
    for pool in pools:
        pool.shutdown()


# ---------- отчёт ----------

def _answers(con, stage, ids):
    """{кандидат: {listing_id: ответ}} плюс {кандидат: [(секунды, ошибка)]} для сводки."""
    got, calls = {}, {}
    if stage == "vision":                      # рабочая оценка фото — тоже участник
        for r in con.execute("SELECT listing_id, model, raw FROM vision"):
            if r["listing_id"] in ids:
                got.setdefault(f"{MAIN} ({r['model']})", {})[r["listing_id"]] = json.loads(r["raw"])
    else:
        for r in con.execute("SELECT * FROM analyst"):
            if r["listing_id"] in ids:
                got.setdefault(f"{MAIN} ({r['model']})", {})[r["listing_id"]] = dict(r)
    for r in con.execute("SELECT * FROM compare_runs WHERE stage = ? ORDER BY candidate", (stage,)):
        if r["listing_id"] not in ids:
            continue
        label = f"{r['candidate']} ({r['model']})"
        calls.setdefault(label, []).append((r["seconds"], r["error"]))
        if r["answer"]:
            got.setdefault(label, {})[r["listing_id"]] = json.loads(r["answer"])
    return got, calls


def _majority(values):
    """Самое частое значение; при ничьей — None (единого мнения нет)."""
    top = Counter(values).most_common(2)
    if not top or (len(top) > 1 and top[0][1] == top[1][1]):
        return None
    return top[0][0]


def _summary_table(got, calls, ids, consensus_fn, columns):
    """Сводная таблица: по строке на кандидата."""
    head = "".join(f"<th>{c}</th>" for c in ["Модель", "Ответов", "Ошибок", "Среднее время, с"] + columns)
    rows = []
    for label in sorted(set(got) | set(calls)):
        ans = got.get(label, {})
        cl = calls.get(label, [])
        errors = sum(1 for _, e in cl if e)
        secs = [s for s, e in cl if not e and s]
        cells = [label, f"{len(ans)}/{len(ids)}", errors, f"{statistics.mean(secs):.0f}" if secs else "—"]
        cells += consensus_fn(label, ans)
        rows.append("<tr>" + "".join(f"<td>{html.escape(str(c))}</td>" for c in cells) + "</tr>")
    return f"<table><tr>{head}</tr>{''.join(rows)}</table>"


def build_report(cfg, con, root, path):
    """Строит страницу сравнения: сводка по моделям и разбор каждой квартиры."""
    con.executescript(SCHEMA_SQL + vision.SCHEMA_SQL + analyst.SCHEMA_SQL)   # рабочих таблиц может ещё не быть
    ids = {r[0] for r in con.execute("SELECT listing_id FROM compare_sample")}
    if not ids:
        print("Выборки для сравнения ещё нет — запустите: run.py compare")
        return
    flats = {f["id"]: f for f in load_flats(con) if f["id"] in ids}
    vis, vis_calls = _answers(con, "vision", ids)
    ana, ana_calls = _answers(con, "analyst", ids)

    # «Мнение большинства» по каждой квартире.
    med_level = {i: statistics.median(levels) for i in ids
                 if (levels := [a[i]["finish_level"] for a in vis.values() if i in a])}
    maj = {f: {i: _majority([a[i][f] for a in vis.values() if i in a]) for i in ids}
           for f in ("kitchen_set", "furniture", "wear")}
    maj_verdict = {i: _majority([a[i]["verdict"] for a in ana.values() if i in a]) for i in ids}

    def vision_cols(label, ans):
        if not ans:
            return ["—"] * 5
        dev = [abs(a["finish_level"] - med_level[i]) for i, a in ans.items()]
        agree = lambda f: [a[f] == maj[f][i] for i, a in ans.items() if maj[f][i] is not None]
        share = lambda xs: f"{100 * sum(xs) / len(xs):.0f}%" if xs else "—"
        return [f"{statistics.mean(dev):.2f}", sum(1 for d in dev if d >= 2),
                share(agree("kitchen_set")), share(agree("furniture")), share(agree("wear"))]

    def analyst_cols(label, ans):
        if not ans:
            return ["—"] * 2
        c = Counter(a["verdict"] for a in ans.values())
        agree = [a["verdict"] == maj_verdict[i] for i, a in ans.items() if maj_verdict[i]]
        return [f"look {c['look']} / doubt {c['doubt']} / skip {c['skip']}",
                f"{100 * sum(agree) / len(agree):.0f}%" if agree else "—"]

    vision_table = _summary_table(
        vis, vis_calls, ids, vision_cols,
        ["Отклонение отделки от медианы", "Промахов на 2+ балла",
         "Кухня: согласие", "Мебель: согласие", "Износ: согласие"])
    analyst_table = _summary_table(
        ana, ana_calls, ids, analyst_cols, ["Вердикты", "Согласие с большинством"])

    # Сначала квартиры, где модели сильнее всего разошлись.
    def spread(i):
        levels = [a[i]["finish_level"] for a in vis.values() if i in a]
        verdicts = {a[i]["verdict"] for a in ana.values() if i in a}
        return (max(levels) - min(levels) if levels else 0) + len(verdicts)

    cards = []
    for i in sorted(ids, key=spread, reverse=True):
        f = flats.get(i)
        if not f:
            continue
        sheets = sorted((root / "data" / "photos" / str(i) / "sheets").glob("sheet*.jpg"))
        rel = [Path(os.path.relpath(s, Path(path).parent)).as_posix() for s in sheets]   # путь от страницы
        imgs = "".join(f'<a href="{s}" target="_blank"><img src="{s}" loading="lazy"></a>' for s in rel)
        vrows = "".join(
            f"<tr><td>{html.escape(label)}</td><td><b>{a[i]['finish_level']}</b> "
            f"{analyst.LEVELS[a[i]['finish_level']]}</td><td>{a[i]['confidence']}</td><td>{a[i]['wear']}</td>"
            f"<td>{a[i]['furniture']}</td><td>{a[i]['kitchen_set']}</td><td>{a[i]['trust']}</td>"
            f"<td>{sum(1 for c in a[i]['claims'] if c['status'] == 'contradicted')}</td>"
            f"<td>{html.escape(a[i]['summary'])}</td></tr>"
            for label, a in sorted(vis.items()) if i in a)
        arows = "".join(
            f"<tr><td>{html.escape(label)}</td><td class='{a[i]['verdict']}'><b>{a[i]['verdict']}</b></td>"
            f"<td>{html.escape(a[i]['reason'])}</td><td>{html.escape(a[i]['risk'])}</td></tr>"
            for label, a in sorted(ana.items()) if i in a)
        cards.append(f"""
<section>
  <h3><a href="https://krisha.kz/a/show/{i}" target="_blank">{i}</a> —
      {f['rooms']}-комн., {f['area']} м², {f['price'] / 1e6:.1f} млн, {html.escape(f['district'] or '')}
      {html.escape(f['complex'] or '')}</h3>
  <p class="text">{html.escape(f['description'] or 'текста нет')}</p>
  <div class="sheets">{imgs or 'фото нет'}</div>
  <table><tr><th>Модель</th><th>Отделка</th><th>Уверенность</th><th>Износ</th><th>Мебель</th>
    <th>Кухня</th><th>Доверие</th><th>Опровергнуто</th><th>Кратко</th></tr>{vrows}</table>
  {f'<table><tr><th>Модель</th><th>Вердикт</th><th>Почему</th><th>Риск</th></tr>{arows}</table>' if arows else ''}
</section>""")

    page = f"""<!doctype html><meta charset="utf-8"><title>Сравнение моделей ИИ</title>
<style>
 body {{ font: 14px system-ui, sans-serif; margin: 0 auto; padding: 16px; max-width: 1400px; color: #222; }}
 table {{ border-collapse: collapse; margin: 8px 0 16px; width: 100%; }}
 th, td {{ border: 1px solid #ddd; padding: 4px 8px; text-align: left; vertical-align: top; }}
 th {{ background: #f4f4f4; }}
 section {{ border-top: 2px solid #ccc; padding-top: 8px; margin-top: 24px; }}
 .sheets img {{ max-width: 49%; margin: 2px; }}
 .text {{ color: #555; }}
 .look {{ background: #e3f6e3; }} .doubt {{ background: #fff4d6; }} .skip {{ background: #fbe3e3; }}
</style>
<h1>Сравнение моделей ИИ</h1>
<p>Выборка: {len(ids)} квартир, равномерно по уровням отделки. Правильного ответа нет, поэтому
«отклонение» считается от медианы всех моделей — это подсказка, а не истина: смотрите фото ниже.
Аналитики получают на вход одну и ту же рабочую оценку фото.</p>
<h2>Оценка фото (vision)</h2>{vision_table}
<h2>Аналитик</h2>{analyst_table}
<h2>По квартирам (сначала самые спорные)</h2>
{''.join(cards)}
"""
    Path(path).write_text(page, encoding="utf-8")
    print(f"Сравнение: {path}")
