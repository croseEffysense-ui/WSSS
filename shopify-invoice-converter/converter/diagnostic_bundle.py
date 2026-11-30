"""Dossier de diagnostic de l'assistant de création de modèle : ce qu'un collègue envoie à l'administrateur quand
la création échoue (bouton « 🆘 Je n'y arrive pas »).

Contenu du .zip : rapport.txt (contrôles et choix, lisible), trace.json (rôle et motif de chaque ligne, colonnes et leurs
positions), modele_propose.json, mots.json (mots et positions : rejouable sans le PDF, voir load_pages_fixture),
page_N.png (aperçu annoté) et, seulement si demandé, la facture PDF.
Option « anonymiser » : les lettres sont brouillées (de façon reproductible : un même mot donne toujours le même
résultat) sauf dans les en-têtes du tableau et les références ; chiffres, ponctuation, positions et largeurs sont conservés.
Module sans Streamlit : testable isolément. Un dossier rejoué devient un test de non-régression (tests/fixtures/).
"""
from __future__ import annotations

import hashlib
import io
import json
import re
import zipfile
from dataclasses import asdict
from datetime import datetime
from pathlib import Path
from typing import Optional, Union

from .table_parser import ROLE_HEADER, SIZE_TOKEN_RE, SKU_TOKEN_RE, Line, TableTrace, Word, pages_text

FORMAT_VERSION = 1
_LOWER, _UPPER = "abcdefghijklmnopqrstuvwxyz", "ABCDEFGHIJKLMNOPQRSTUVWXYZ"


# ----------------------------- Mots <-> JSON -----------------------------
def pages_to_json(pages: list[list[Line]]) -> dict:
    """Pages de mots positionnés -> structure JSON (rejouable sans le PDF)."""
    return {
        "version": FORMAT_VERSION,
        "pages": [
            [[{"text": w.text, "x0": w.x0, "x1": w.x1, "top": w.top, "bottom": w.bottom, **({"bold": True} if w.bold else {})}
              for w in line.words] for line in lines]
            for lines in pages
        ],
    }


def pages_from_json(data: dict) -> list[list[Line]]:
    """Structure JSON -> pages de mots positionnés (lignes conservées telles quelles)."""
    return [
        [Line(n, [Word(w["text"], w["x0"], w["x1"], w["top"], w["bottom"], bool(w.get("bold"))) for w in words])
         for words in lines]
        for n, lines in enumerate(data.get("pages", []), start=1)
    ]


def load_pages_fixture(source: Union[str, Path, bytes, dict]) -> list[list[Line]]:
    """mots.json d'un dossier de diagnostic (chemin, contenu ou dict) -> pages, pour rejouer une lecture dans un test."""
    if isinstance(source, dict):
        return pages_from_json(source)
    if isinstance(source, bytes):
        return pages_from_json(json.loads(source.decode("utf-8")))
    return pages_from_json(json.loads(Path(source).read_text(encoding="utf-8")))


# ----------------------------- Anonymisation -----------------------------
def scramble(word: str) -> str:
    """Lettres remplacées de façon reproductible (même mot -> même résultat), casse, chiffres et ponctuation gardés."""
    seed = hashlib.sha256(word.encode("utf-8")).digest()
    out = []
    for i, ch in enumerate(word):
        k = seed[i % len(seed)]
        if ch.isalpha() and ch.isascii():
            out.append((_UPPER if ch.isupper() else _LOWER)[k % 26])
        elif ch.isalpha():  # lettre accentuée : remplacée aussi
            out.append(_UPPER[k % 26] if ch.isupper() else _LOWER[k % 26])
        else:
            out.append(ch)
    return "".join(out)


def _keep(word: str) -> bool:
    """Gardés tels quels, utiles au diagnostic et sans rien d'identifiant : références (lettres et chiffres mêlés),
    tailles (« XS », « O/S ») et libellés de ligne (« MSRP: », « Taille: »)."""
    is_ref = bool(SKU_TOKEN_RE.match(word)) and any(c.isdigit() for c in word) and any(c.isalpha() for c in word)
    return is_ref or bool(SIZE_TOKEN_RE.match(word)) or (word.endswith(":") and len(word) <= 12)


def anonymize_pages(pages: list[list[Line]], header_keys: set[tuple[int, float]] = frozenset()) -> list[list[Line]]:
    """Copie des pages, lettres brouillées sauf : lignes d'en-tête du tableau (`header_keys` = (page, haut arrondi)) et références."""
    out: list[list[Line]] = []
    for lines in pages:
        page: list[Line] = []
        for line in lines:
            keep_line = (line.page, round(line.top, 1)) in header_keys
            words = [Word(w.text if keep_line or _keep(w.text) else scramble(w.text), w.x0, w.x1, w.top, w.bottom, w.bold)
                     for w in line.words]
            page.append(Line(line.page, words))
        out.append(page)
    return out


def anonymize_text(text: str, keep_words: set[str] = frozenset()) -> str:
    """Même brouillage pour un texte libre (mots gardés : références et libellés d'en-tête)."""
    return re.sub(r"\S+", lambda m: m.group(0) if m.group(0) in keep_words or _keep(m.group(0)) else scramble(m.group(0)), text or "")


# ----------------------------- Dossier -----------------------------
def trace_to_json(trace: Optional[TableTrace]) -> dict:
    if trace is None:
        return {"columns": [], "lines": [], "cells": [], "problem": ""}
    return {
        "columns": [{"label": c.label, "field": c.field, "x0": c.x0, "x1": c.x1} for c in trace.columns],
        "lines": [asdict(lt) for lt in trace.lines],
        "cells": trace.cells,
        "problem": trace.problem,
    }


def build_bundle(
    *,
    pages: list[list[Line]],
    trace: Optional[TableTrace] = None,
    template: Optional[dict] = None,
    report: str = "",
    choices: Optional[dict] = None,
    file_name: str = "",
    pdf_bytes: Optional[bytes] = None,
    page_images: Optional[dict[int, bytes]] = None,
    anonymize: bool = False,
    now: Optional[datetime] = None,
) -> bytes:
    """Fichier .zip du dossier de diagnostic. `report` = contrôles (QualityReport.text()) ; `choices` = choix faits dans
    l'assistant ; le PDF n'est joint que s'il est fourni ET que le dossier n'est pas anonymisé."""
    header_keys = {(lt.page, lt.y) for lt in (trace.lines if trace else []) if lt.role == ROLE_HEADER}
    keep_words = {w.text for lines in pages for line in lines for w in line.words if (line.page, round(line.top, 1)) in header_keys}
    words = anonymize_pages(pages, header_keys) if anonymize else pages
    trace_json = trace_to_json(trace)
    if anonymize:
        for lt in trace_json["lines"]:
            lt["text"], lt["detail"] = anonymize_text(lt["text"], keep_words), anonymize_text(lt["detail"], keep_words)
        trace_json["cells"] = [{k: anonymize_text(v, keep_words) for k, v in row.items()} for row in trace_json["cells"]]
    stamp = (now or datetime.now()).strftime("%Y-%m-%d %H:%M")
    head = [
        "Dossier de diagnostic — création de modèle de facture",
        f"Date : {stamp}",
        f"Fichier : {'(anonymisé)' if anonymize else (file_name or '—')}",
        f"Pages : {len(pages)} · mots positionnés : {sum(len(line.words) for lines in pages for line in lines)}",
        "",
        "Choix faits dans l'assistant :",
        *(f"- {k} : {v}" for k, v in (choices or {}).items()),
        "",
        "Contrôles :",
        report or "(aucun)",
        "",
        "Modèle proposé :",
        json.dumps(template or {}, ensure_ascii=False, indent=2),
    ]
    if trace and trace.problem:
        head += ["", f"Problème signalé par la lecture : {trace.problem}"]
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("rapport.txt", "\n".join(head))
        z.writestr("trace.json", json.dumps(trace_json, ensure_ascii=False, indent=1))
        z.writestr("modele_propose.json", json.dumps(template or {}, ensure_ascii=False, indent=2))
        z.writestr("mots.json", json.dumps(pages_to_json(words), ensure_ascii=False))
        z.writestr("texte.txt", pages_text(words))
        if not anonymize:
            for n, png in sorted((page_images or {}).items()):
                z.writestr(f"page_{n}.png", png)
            if pdf_bytes:
                z.writestr(file_name or "facture.pdf", pdf_bytes)
    return buf.getvalue()
