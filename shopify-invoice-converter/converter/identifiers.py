"""Identifiants d'un fournisseur trouvés dans le texte d'une facture : n° de TVA intracommunautaire, SIREN / SIRET,
domaines e-mail et web.

Tolérant à la mise en page des PDF : n° de TVA espacé (« GB137 5548 50 », « FR71 419 568 217 »), ou coupé sur deux lignes
(« FR 55 » … puis « SIREN 403 419 393 » : la TVA française est reconstituée à partir du SIREN, sa clé étant calculable).
Chaque n° est validé par sa longueur (et sa clé pour la France) : un IBAN (« FR76 3000 4… ») n'est jamais pris pour une TVA.
Nos propres identifiants (réglage `own_identifiers`) sont signalés pour ne jamais être proposés comme ceux du fournisseur.
Module pur (ni Streamlit ni autre module du projet).
"""
from __future__ import annotations

import re
from dataclasses import dataclass, replace
from typing import Iterable, Optional

KIND_VAT = "TVA"
KIND_SIREN = "SIREN"
KIND_DOMAIN = "domaine"

# Corps du n° de TVA (après le code pays) : format par pays
VAT_FORMATS: dict[str, str] = {
    "FR": r"[0-9A-Z]{2}\d{9}",
    "DE": r"\d{9}",
    "GB": r"\d{9}|\d{12}",
    "IT": r"\d{11}",
    "ES": r"[0-9A-Z]\d{7}[0-9A-Z]",
    "BE": r"[01]\d{9}",
    "NL": r"\d{9}B\d{2}",
    "LU": r"\d{8}",
    "AT": r"U\d{8}",
    "PT": r"\d{9}",
    "IE": r"\d[0-9A-Z+*]\d{5}[A-Z]{1,2}",
    "DK": r"\d{8}",
    "SE": r"\d{12}",
    "PL": r"\d{10}",
}
# code pays en majuscules, pas collé à une lettre ou un chiffre (« LES 123 » ou « 3FR » ne comptent pas)
VAT_START_RE = re.compile(r"(?<![A-Za-z0-9])(" + "|".join(VAT_FORMATS) + r")(?=\s?[0-9A-Z])")
SIREN_RE = re.compile(r"\b(?:SIREN|SIRET|RCS)\b[^0-9\n]{0,25}((?:\d[ .]?){9,14})", re.I)
EMAIL_DOMAIN_RE = re.compile(r"[\w.+-]+@([\w-]+(?:\.[\w-]+)+)")
WEB_DOMAIN_RE = re.compile(r"\bwww\.([\w-]+(?:\.[\w-]+)+)", re.I)
_MAX_VAT_TOKENS = 6  # « FR 71 419 568 217 » : le n° peut être découpé en 5 morceaux
IBAN_LABEL_RE = re.compile(r"\b(iban|bic|swift|rib)\b\W*$", re.I)  # libellé juste avant le code pays


@dataclass(frozen=True)
class Identifier:
    value: str  # forme compacte : « GB137554850 », « 403419393 », « vfc.com »
    kind: str  # KIND_VAT | KIND_SIREN | KIND_DOMAIN
    context: str = ""  # ligne du PDF où il figure (pour que l'utilisateur reconnaisse le bon)
    own: bool = False  # c'est un des nôtres (Wall Street) : jamais celui du fournisseur
    derived: bool = False  # TVA reconstituée à partir du SIREN (n° coupé ou absent du PDF)


def squash(text: str) -> str:
    """Lettres et chiffres seulement, en majuscules : « FR71 419 568 217 » -> « FR71419568217 »."""
    return re.sub(r"[^0-9A-Za-z]+", "", str(text or "")).upper()


def luhn_ok(digits: str) -> bool:
    """Clé de Luhn (SIREN, SIRET)."""
    total = 0
    for i, ch in enumerate(reversed(digits)):
        d = int(ch) * (2 if i % 2 else 1)
        total += d - 9 if d > 9 else d
    return total % 10 == 0


def fr_vat_key(siren: str) -> str:
    """Clé de la TVA française d'un SIREN : (12 + 3 × (SIREN mod 97)) mod 97, sur 2 chiffres."""
    return f"{(12 + 3 * (int(siren) % 97)) % 97:02d}"


def fr_vat_from_siren(siren: str) -> str:
    return f"FR{fr_vat_key(siren)}{siren}"


def valid_vat(vat: str) -> bool:
    """N° de TVA plausible : format du pays, et clé exacte pour la France (si elle est numérique)."""
    vat = squash(vat)
    country, body = vat[:2], vat[2:]
    pattern = VAT_FORMATS.get(country)
    if not pattern or not re.fullmatch(pattern, body):
        return False
    if country == "FR" and body[:2].isdigit():
        return body[:2] == fr_vat_key(body[2:])
    return True


def siren_of(identifier: str) -> Optional[str]:
    """SIREN d'une TVA française ou d'un SIREN / SIRET ; None sinon."""
    s = squash(identifier)
    if s.startswith("FR") and len(s) == 13 and s[4:].isdigit():
        return s[4:]
    if s.isdigit() and len(s) in (9, 14):
        return s[:9]
    return None


CONTEXT_CHARS = 120


def _context(line: str, value: str = "") -> str:
    """Ligne du PDF autour de l'identifiant (fenêtre de 120 caractères centrée sur lui si la ligne est longue)."""
    text = re.sub(r"\s+", " ", line).strip()
    if len(text) <= CONTEXT_CHARS:
        return text
    pos = text.upper().find(value[:4].upper()) if value else -1
    start = max(0, min(pos - CONTEXT_CHARS // 2, len(text) - CONTEXT_CHARS)) if pos >= 0 else 0
    return ("…" if start else "") + text[start : start + CONTEXT_CHARS].strip() + ("…" if start + CONTEXT_CHARS < len(text) else "")


def _vats_in_line(line: str) -> list[str]:
    """N° de TVA d'une ligne : code pays suivi de 1 à 6 morceaux, recollés jusqu'à former un n° valide."""
    found: list[str] = []
    for m in VAT_START_RE.finditer(line):
        if IBAN_LABEL_RE.search(line[: m.start()]):
            continue  # « IBAN: BE19 0018 1502 6412 » : un compte bancaire, pas un n° de TVA
        tokens: list[str] = []
        for token in line[m.end():].split()[:_MAX_VAT_TOKENS]:
            if not re.fullmatch(r"[0-9A-Z+*]+", token):
                break
            tokens.append(token)
        # la plus COURTE combinaison valide : « GB137 5548 50 123 » ne doit pas devenir un n° à 12 chiffres
        k = next((k for k in range(1, len(tokens) + 1) if valid_vat(m.group(1) + "".join(tokens[:k]))), None)
        if k is None:
            continue
        if len(tokens) > k and k > 1 and re.fullmatch(r"\d{4}", tokens[k - 1]) and re.fullmatch(r"\d{3,4}", tokens[k]):
            continue  # groupes de 4 chiffres qui continuent après le n° : un IBAN sans son libellé
        found.append(m.group(1) + "".join(tokens[:k]))
    return found


def is_own(value: str, own: Iterable[str]) -> bool:
    """L'identifiant est-il l'un des nôtres ? (même n°, même SIREN, ou même domaine / sous-domaine)."""
    s, siren = squash(value), siren_of(value)
    for o in own:
        so = squash(o)
        if not so:
            continue
        if s == so or (siren and siren == siren_of(o)):
            return True
        if "." in o and (value.lower() == o.lower() or value.lower().endswith("." + o.lower())):
            return True
    return False


def find_identifiers(text: str, own: Iterable[str] = ()) -> list[Identifier]:
    """Identifiants trouvés dans le texte, dans l'ordre d'apparition, sans doublon ; les nôtres marqués `own`."""
    own = [o for o in own if str(o).strip()]
    found: list[Identifier] = []
    seen: set[tuple[str, str]] = set()

    def add(value: str, kind: str, line: str, derived: bool = False) -> None:
        if (kind, value) not in seen:
            seen.add((kind, value))
            found.append(Identifier(value, kind, _context(line, value), is_own(value, own), derived))

    for line in str(text or "").splitlines():
        for vat in _vats_in_line(line):
            add(vat, KIND_VAT, line)
        for m in SIREN_RE.finditer(line):
            digits = re.sub(r"\D", "", m.group(1))
            if len(digits) >= 9 and luhn_ok(digits[:9]):
                add(digits[:9], KIND_SIREN, line)
        for m in [*EMAIL_DOMAIN_RE.finditer(line), *WEB_DOMAIN_RE.finditer(line)]:
            add(m.group(1).lower().rstrip("."), KIND_DOMAIN, line)

    # TVA française coupée ou absente : reconstituée à partir du SIREN (sa clé est calculable)
    vat_sirens = {siren_of(i.value) for i in found if i.kind == KIND_VAT}
    for ident in [i for i in found if i.kind == KIND_SIREN and i.value not in vat_sirens]:
        vat = fr_vat_from_siren(ident.value)
        found.append(replace(ident, value=vat, kind=KIND_VAT, own=is_own(vat, own), derived=True))
        vat_sirens.add(ident.value)
    return found


IDENTIFIER_RE = re.compile(r"\b(?:FR|DE|GB|IT|ES|BE|NL|LU|AT|PT|IE|DK|SE|PL)[0-9A-Z]{8,12}\b")


def identifier_suggestions(text: str) -> list[str]:
    """Ancienne liste simple (n° de TVA compacts et domaines e-mail, nôtres compris), venue de debug_ui.py.

    Préférer supplier_identifiers : TVA espacées ou coupées, SIREN, et jamais nos propres identifiants."""
    found = [m.group(0) for m in IDENTIFIER_RE.finditer(text or "")] + [m.group(1).lower() for m in EMAIL_DOMAIN_RE.finditer(text or "")]
    return list(dict.fromkeys(f for f in found if any(ch.isdigit() for ch in f) or "." in f))


def supplier_identifiers(text: str, own: Iterable[str] = ()) -> list[Identifier]:
    """Identifiants proposables comme « texte qui reconnaît le fournisseur » : TVA d'abord, jamais les nôtres."""
    order = {KIND_VAT: 0, KIND_SIREN: 1, KIND_DOMAIN: 2}
    candidates = [i for i in find_identifiers(text, own) if not i.own]
    return sorted(candidates, key=lambda i: order[i.kind])  # tri stable : ordre d'apparition conservé par sorte
