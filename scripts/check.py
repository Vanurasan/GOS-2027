"""Проверка связности базы и, по запросу, побайтовая сверка с оригиналами."""
import argparse
from collections import Counter, defaultdict
import hashlib
import json
from pathlib import Path
import re
from urllib.parse import unquote
import zipfile

ROOT = Path(__file__).resolve().parents[1]
STATUSES = {"FULL", "PARTIAL", "MISSING", "OUTDATED", "CONFLICT", "NOT_ASSESSED"}


def require(condition, message):
    if not condition:
        raise ValueError(message)


def unique(records, field):
    result = {}
    for record in records:
        key = record[field]
        require(key not in result, f"Повтор {field} = {key}")
        result[key] = record
    return result


def digest(stream):
    checksum = hashlib.sha256()
    for block in iter(lambda: stream.read(1 << 20), b""):
        checksum.update(block)
    return checksum.hexdigest()


def check_originals(folder, files, program):
    from pypdf import PdfReader

    containers = [r for r in files.values() if r["id"].startswith("ORG-")]
    for record in containers:
        path = folder / record["path"]
        with path.open("rb") as stream:
            require(digest(stream) == record["sha256"], f"SHA-256 оригинала {path.name}")
        if record["kind"] != "zip":
            continue
        members = [r for r in files.values() if r.get("original_id") == record["id"]]
        with zipfile.ZipFile(path) as archive:
            names = [i.filename for i in archive.infolist() if not i.is_dir()]
            require(Counter(names) == Counter(r["path"] for r in members), path.name)
            for item in members:
                with archive.open(item["path"]) as stream:
                    require(digest(stream) == item["sha256"], item["id"])

    pdf = PdfReader(folder / files[program["source_id"]]["path"])
    expected = defaultdict(list)
    headings = {s["first"]: s for s in program["sections"]}
    for q in program["questions"]:
        page = expected[q["page"]]
        if q["number"] in headings:
            section = headings[q["number"]]
            page.append(f"{section['id']}. {section['title']}")
        page.append(f"{q['number']}. {q['original']}")
    require(set(expected) == set(range(1, len(pdf.pages) + 1)), "Набор страниц программы")
    for n, page in enumerate(pdf.pages, 1):
        text = page.extract_text(extraction_mode="layout")
        header = "(вопросы разбиты по областям знаний)"
        require(header in text, f"Колонтитул с. {n}")
        body = text.split(header, 1)[1].strip()
        lines = body.splitlines()
        require(lines[-1].strip() == str(n), f"Номер страницы {n}")
        normalized = " ".join(" ".join(lines[:-1]).split()).replace("SHA- 3.", "SHA-3.")
        require(normalized == " ".join(expected[n]), f"Текст или граница раздела, с. {n}")
    print(f"Оригиналы: {len(containers)}. Состав и хеши записей ZIP совпадают. Сверены {len(pdf.pages)} страниц PDF.")


def check_research(data, questions, files):
    sources = unique(data["sources/EXTERNAL_SOURCES.json"]["sources"], "id")
    claims = unique(data["research/EVIDENCE.json"]["claims"], "id")
    checkpoint = data["research/master-research-01/CHECKPOINT.json"]
    answers = unique(checkpoint["questions"], "question_id")
    require(sources.keys().isdisjoint(files), "Пересечение внешних и архивных ID")
    require(answers.keys() <= questions.keys(), "Неизвестная карточка исследования")
    require(answers.keys() == {e["question_id"] for e in claims.values()}, "Тезисы карточек")
    require(checkpoint["next"] in questions.keys() - answers.keys()
            if checkpoint["next"] else answers.keys() == questions.keys(), "Очередь исследования")
    for sid, source in sources.items():
        ids = source["subtopic_ids"]
        require(ids and sorted({a.split("-")[0] for a in ids}) == source["question_ids"], sid)
        require(source["url"].startswith(("https://", "http://")) and source["locators"], sid)
    for qid, entry in answers.items():
        atoms = {a["id"] for a in questions[qid]["subtopics"]}
        card = (ROOT / questions[qid]["path"]).read_text(encoding="utf8")
        ids = [eid for eid, e in claims.items() if e["question_id"] == qid]
        require(sorted(ids) == entry["claim_ids"] == re.findall(r"^### (E\d+-\d+)$", card, re.M), qid)
        covered, partial = set(), set()
        for eid in ids:
            e = claims[eid]
            require(eid.startswith(f"E{qid[1:]}-") and f"](#{eid.lower()})" in card, eid)
            require(e["claim"] in card and e["subtopic_ids"] and e["sources"], eid)
            require(e["status"] in {"AUTHOR_CHECKED", "PARTIAL"}, eid)
            covered.update(e["subtopic_ids"])
            if e["status"] == "PARTIAL":
                partial.update(e["subtopic_ids"])
            for ref in e["sources"]:
                sid = ref["source_id"]
                require(sid in files or sid in sources, f"{eid} · {sid}")
                if sid in sources:
                    require(ref["locator"] in sources[sid]["locators"], f"{eid} · {sid}")
                    require(set(e["subtopic_ids"]) <= set(sources[sid]["subtopic_ids"]), eid)
        require(covered == atoms and sorted(partial) == entry["partial_subtopics"], qid)
        require(sorted(atoms - partial) == entry["complete_subtopics"], qid)
        expected = "PARTIAL" if partial else "READY_FOR_INDEPENDENT_REVIEW"
        require(entry["status"] == expected and f"**{expected}**" in card, qid)
    print(f"Исследование: {len(answers)} карточек, {len(claims)} тезисов, {len(sources)} внешних источников.")


def check(folder=None):
    paths = [p for p in ROOT.rglob("*") if p.is_file() and ".git" not in p.relative_to(ROOT).parts]
    data = {p.relative_to(ROOT).as_posix(): json.loads(p.read_text(encoding="utf8"))
            for p in paths if p.suffix == ".json"}
    inventory = data["sources/SOURCE_INVENTORY.json"]
    files = unique(inventory["files"], "id")
    program = data["questions/QUESTIONS.json"]
    questions = unique(program["questions"], "id")
    sections = unique(program["sections"], "id")
    concepts = unique(program["concepts"], "id")
    matrix = data["research/COVERAGE_MATRIX.json"]
    coverage = unique(matrix["questions"], "question_id")
    progress = unique(data["progress/QUESTION_PROGRESS.json"]["questions"], "question_id")
    require(list(questions) == [f"Q{i:03}" for i in range(1, 68)], "Нумерация программы")
    require(list(sections) == list(range(1, 6)), "Пять разделов программы")
    require(questions.keys() == coverage.keys() == progress.keys(), "Состав вопросов в реестрах")
    registered = {ROOT / q["path"] for q in questions.values()}
    actual = set((ROOT / "questions").glob("*/*.md"))
    require(actual == registered and len(actual) == len(questions), "Состав карточек")
    additional = (ROOT / "research/ADDITIONAL_TOPICS.md").read_text(encoding="utf8")
    extra_ids = re.findall(r"^## (X\d+) · ", additional, re.M)
    require(len(set(extra_ids)) == len(extra_ids), "ID дополнительных тем")
    all_atoms = set()
    by_source = defaultdict(set)
    totals = Counter()
    matrix_md = (ROOT / "research/COVERAGE_MATRIX.md").read_text(encoding="utf8")
    for qid, q in questions.items():
        section = sections[q["section"]]
        require(section["first"] <= q["number"] <= section["last"], qid)
        require(qid == f"Q{q['number']:03}" and q["source_id"] in files, qid)
        require(Path(q["path"]).parent.name == section["directory"], qid)
        require(set(q["related_questions"]) <= questions.keys() and qid not in q["related_questions"], qid)
        require(set(q["concept_ids"]) == {k for k, c in concepts.items() if qid in c["question_ids"]}, qid)
        card = (ROOT / q["path"]).read_text(encoding="utf8")
        require(re.findall(r"^## (\d+)\. ", card, re.M) == [str(i) for i in range(1, 18)], qid)
        require(f"## 1. Оригинальная формулировка\n\n{q['original']}\n\n## 2." in card, qid)
        subs = unique(q["subtopics"], "id")
        evidence = unique(coverage[qid]["subtopics"], "subtopic_id")
        learning = unique(progress[qid]["subtopics"], "subtopic_id")
        require(subs.keys() == evidence.keys() == learning.keys(), qid)
        require(all_atoms.isdisjoint(subs), qid)
        all_atoms.update(subs)
        count = Counter()
        source_set = set()
        for aid, a in evidence.items():
            status = a["status"]
            require(re.fullmatch(qid + r"-T\d{2,}", aid) and status in STATUSES, aid)
            row = f"| {aid} | {subs[aid]['title']} | {status} |"
            require(row in matrix_md and row in card, aid)
            refs = a["evidence"]
            require(status in {"MISSING", "NOT_ASSESSED"} or refs, f"Нет основания {aid}")
            require(status != "MISSING" or not refs, f"Свидетельство при MISSING {aid}")
            require(status != "CONFLICT" or len({e["source_id"] for e in refs}) >= 2, aid)
            for e in refs:
                sid = e["source_id"]
                require(sid in files and e["locator"] and e["contribution"], aid)
                r = files[sid]
                locator = e["locator"]
                match = re.fullmatch(r"(?:с\. PDF|строки|абз\.|текстовые блоки) (\d+)(?:–(\d+))?", locator)
                if match:
                    require(1 <= int(match[1]) <= int(match[2] or match[1]) <= r["units"], f"{aid} {locator}")
                elif locator == "изображение целиком":
                    require(r["kind"] in {"png", "jpg"}, sid)
                else:
                    require(locator in {v["part"] for v in r.get("embedded_parts", [])}, f"{aid} {locator}")
                source_set.add(sid)
                by_source[sid].add(aid)
            count[status] += 1
        require(source_set == set(coverage[qid]["source_ids"]), qid)
        require({k for k, a in evidence.items() if a["status"] != "FULL"} == set(coverage[qid]["gap_subtopic_ids"]), qid)
        require(coverage[qid]["counts"] == {s: count[s] for s in STATUSES}, qid)
        totals.update(count)
    require(matrix["status_counts"] == {s: totals[s] for s in STATUSES}, "Итог покрытия")
    for sid, r in files.items():
        require(set(r["subtopic_ids"]) == by_source[sid], sid)
        require(set(r["additional_topic_ids"]) <= set(extra_ids), sid)
        if "original_id" in r:
            require(r["original_id"] in files and files[r["original_id"]]["kind"] == "zip", sid)
        for link in r.get("wiki_links", []):
            require(link["target_id"] in files or link["status"] != "разрешена", sid)
        for part in r.get("embedded_parts", []):
            require(part["topic_id"] in all_atoms or part["topic_id"] in extra_ids, sid)
    for c in concepts.values():
        require(set(c["question_ids"]) <= questions.keys(), c["id"])

    check_research(data, questions, files)
    link_count = 0
    for p in paths:
        require(p.suffix.lower() not in {".zip", ".rar", ".7z", ".pdf", ".ppt", ".docx", ".exe", ".dll"}, str(p))
        with p.open("rb") as stream:
            require(stream.read(4) not in {b"PK\x03\x04", b"%PDF", b"Rar!"}, str(p))
        if p.suffix != ".md":
            continue
        body = p.read_text(encoding="utf8")
        for sid in re.findall(r"\b(?:ORG|A[12])-\d{3}\b", body):
            require(sid in files, f"{p.name}: {sid}")
        for target in re.findall(r"\[[^\]\n]*\]\(([^)\n]+)\)", body):
            if re.match(r"https?://", target):
                continue
            name, _, fragment = target.partition("#")
            dest = (p.parent / unquote(name)).resolve() if name else p
            require(dest.is_relative_to(ROOT) and dest.exists(), f"{p.name}: {target}")
            if fragment:
                require(dest.suffix == ".md", target)
                headings = re.findall(r"^#{1,6} (.*)$", dest.read_text(encoding="utf8"), re.M)
                require(fragment in {h.lower().replace(" ", "-") for h in headings}, target)
            link_count += 1
    if folder:
        check_originals(folder, files, program)
    print(f"OK: {len(questions)} вопросов, {len(all_atoms)} подтем, {len(files)} исходных записей, "
          f"{len(data)} JSON, {link_count} внутренних ссылок.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--originals", type=Path, help="внешняя папка с исходными ZIP и PDF, для PDF нужен pypdf")
    args = parser.parse_args()
    try:
        check(args.originals)
    except (ValueError, KeyError, OSError, ImportError, zipfile.BadZipFile) as error:
        parser.exit(1, f"Ошибка проверки: {error}\n")
