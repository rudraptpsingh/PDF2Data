"""Read the PowerLex taxonomy: bodies, document types, statuses, glossary, instruments and rules.

    from powerlex_taxonomy import load
    tx = load()                       # dist/powerlex-taxonomy.json if built, else the taxonomy/ and rules/ files
    tx.body("Grid-India")             # -> {"code": "GRID-INDIA", ...}
    tx.type("CERC-15")["label"]       # -> "Record of proceedings"
    tx.classify(url, label, body, kind=None, title=None)  # -> {"type": "CERC-15", "rule": "cerc.rop", "confidence": "high", ...} or None
    tx.status("draft_notification")   # -> {"id": "draft_notified", "group": "draft", ...}
    tx.expand("GNA")                  # -> glossary entries
"""
from __future__ import annotations

import json
import re
import urllib.parse
from functools import lru_cache
from pathlib import Path

from . import listing

ROOT = Path(__file__).resolve().parents[1]  # vendored: the bundle sits next to this package


class Taxonomy:
    def __init__(self, data: dict):
        self.data = data
        self.version = data.get("version")
        self.bodies = data["bodies"]
        self.types = {t["id"]: t for t in data["document_types"]}
        self.statuses = data["statuses"]
        self.glossary = data["glossary"]
        self.source_rules = data["rules"]["source_rules"]
        self.selection_rules = data["rules"]["selection"]
        self.retrieval = data["rules"]["retrieval"]
        self.citation_classes = data["citation_classes"]
        self.source_specs = data["rules"].get("source_specs", [])
        self.file_types = (data.get("file_types") or {}).get("file_types", [])
        self.listing_headers = data["rules"].get("listing_headers") or {"fields": {}, "ignore": [], "docket_series": {}}
        self.url_hint_patterns = data["rules"].get("url_hints", {})
        self._spell = [(re.compile(r"\b" + re.escape(v) + r"\b", re.I), sp["canonical"])
                       for sp in data.get("spellings", []) for v in sorted(sp["variants"], key=len, reverse=True)]
        self.corrections = {(c["sha256"], c["field"]): c for c in data.get("corrections", [])}
        self.instruments = {i["key"]: i for i in data.get("instruments", {}).get("instruments", [])}
        self._instrument_by = {}
        for i in self.instruments.values():
            for d in i.get("documents") or []:
                for k in (d.get("sha256"), d.get("url")):
                    if k:
                        self._instrument_by.setdefault(k, i["key"])
        # By name within a body, for sites whose file URLs change on every crawl (CEA). A name two instruments share is no key.
        names = {}
        for i in self.instruments.values():
            n = self.instrument_name_key(i.get("name"))
            if n and i.get("body"):
                names.setdefault((i["body"], n), []).append(i["key"])
        self._instrument_by_name = {k: v[0] for k, v in names.items() if len(v) == 1}
        self._alias = {}
        for b in self.bodies:
            for a in [b["code"], *b.get("aliases", [])]:
                self._alias.setdefault(a.upper(), b["code"])
        self._host = {h: b["code"] for b in self.bodies for h in b.get("hosts", [])}
        self._publishers = {}
        for source in data["rules"].get("crawl_sources", []):
            publisher = source.get("publisher")
            if not publisher:
                continue
            for url in source.get("urls", {}).values():
                domain = (urllib.parse.urlsplit(url).hostname or "").removeprefix("www.")
                key = (source["body"], domain)
                known = self._publishers.get(key, publisher)
                self._publishers[key] = publisher if known == publisher else None
        self._host_paths = {}
        for b in self.bodies:
            for domain, prefix in b.get("host_paths", {}).items():
                self._host_paths.setdefault(domain, []).append((prefix, b["code"]))
        self._status = {}
        for s in self.statuses:
            for a in [s["id"], *s.get("aliases", [])]:
                self._status.setdefault(a, s)
        self._role_types = {}
        for t in data["document_types"]:
            for r in t.get("registry_roles", []):
                self._role_types.setdefault(r, []).append(t["id"])

    def normalize(self, text):
        """Lower-case text with every known spelling variant replaced by its canonical form (for matching only)."""
        out = (text or "").lower()
        for rx, canon in self._spell:
            out = rx.sub(canon, out)
        return out

    def body(self, value):
        """Any spelling (code, Map org, Workbench name, alias, crawler partition) -> body record, or None."""
        if not isinstance(value, str) or not value.strip():
            return None
        v = value.strip().upper()
        code = self._alias.get(v) or (v if re.fullmatch(r"[A-Z]{2,6}ERC", v) else None)
        return next((b for b in self.bodies if b["code"] == code), {"code": code, "parent": "SERC"} if code else None)

    def body_of_url(self, url):
        try:
            parsed = urllib.parse.urlsplit(url or "")
            host = parsed.hostname or ""
        except ValueError:
            return None
        for prefix, code in self._host_paths.get(host, []):
            if parsed.path.startswith(prefix):
                return code
        return self._host.get(host) or self._host.get(host.removeprefix("www."))

    def publisher_of_url(self, url):
        """An explicitly configured publication site operator, without document authorship evidence."""
        try:
            parsed = urllib.parse.urlsplit(url or "")
            default_port = {"http": 80, "https": 443}.get(parsed.scheme)
            if default_port is None or parsed.username or parsed.password or parsed.port not in (None, default_port):
                return None
            host = parsed.hostname or ""
        except ValueError:
            return None
        return self._publishers.get((self._host.get(host), host.removeprefix("www.")))

    def type(self, type_id):
        return self.types.get(type_id)

    def types_for_role(self, registry_role):
        """Map registry role (e.g. 'cerc/record-of-proceedings') -> taxonomy type ids."""
        return self._role_types.get(registry_role, [])

    def status(self, value):
        return self._status.get(value if value is not None else "")

    def classify(self, url=None, label=None, body=None, kind=None, title=None, filename=None, record=None):
        """Type from the full source signal. confidence: high (the label, name or folder states it) or low.

        Signals: ``label`` is the listing section the document was found under (e.g. CERC "Regulation (Current)");
        ``kind`` is the document's own label (the second segment of "<section> · <kind>", e.g. "Statement of
        Reasons"); ``title`` is the document's own title; the filename and path come from ``url`` (``filename``, e.g.
        a local upload's file name, is read as one more path segment when the URL does not end with it). A label written
        as "<section> · <kind>" is split, and the part after the last " · " is the kind unless ``kind`` is given.

        Precedence, highest first (within a tier, rules in file order):
          1. hosted rules: one page of a site (`hosted`, `match.path_all`), by the URL's host body whatever body was
             declared (a site can publish another body's documents);
          2. the own kind label against `match.label`;
          3. the document's name: `match.name` regexes against the path (filename included) and `match.title`
             regexes against the title;
          4. the listing section against `match.label`, and the folder (`match.path` substrings of the path).
        Each tier's first matching rule (file order) is that tier's answer. A high-confidence answer from a lower tier
        beats a low-confidence answer from a higher tier (a generic kind such as "Guidelines" is only a hint when the
        title names the scheme); with no high answer the highest tier's low answer stands.
        `match.path_all` substrings must all be in the path for any tier; `match.if_title` (when given) must match the
        title, and a title matching `match.unless_title` skips the rule in every tier. Listing keys gate a rule the same
        way: `match.section` (listing section names, exact), `match.url` (regexes on the lower-cased URL),
        `match.columns` ({printed header: regex on the cell}) and `match.pages_max` need a listing ``record``
        ({columns, pages}) for the last two, and a rule with only listing keys answers in the section tier. `accepts` is the rule's list of types a
        reviewer may confirm instead. `issuer` is the body that issues the matched type (the type's body; for a
        state commission, the commission itself). `signal` names the tier that matched."""
        declared = self.body(body)["code"] if self.body(body) else None
        spec = declared or self.body_of_url(url)
        b = self._rules_body(spec)
        host = self._rules_body(self.body_of_url(url))
        publisher = self.publisher_of_url(url)
        path = self.normalize(_match_path(url, filename))
        section, own = _split_label(label)
        sec = self.normalize(section)
        kd = self.normalize((kind or "").strip() or own)
        ttl = self.normalize((title or "").strip())
        hosted = [r for r in self.source_rules if r.get("hosted") and host and r["body"] == host]
        plain = [r for r in self.source_rules if not r.get("hosted") and r["body"] == b]

        full_url = urllib.parse.unquote(url or "").lower()
        rec = record or {}

        def listed(m):
            # Listing keys: every one given must hold; columns and pages need the listing record.
            if m.get("section") and sec.strip() not in {self.normalize(x).strip() for x in m["section"]}:
                return False
            if m.get("url") and not any(re.search(x, full_url) for x in m["url"]):
                return False
            if m.get("columns"):
                cols = {listing.header_key(k): v for k, v in (rec.get("columns") or {}).items()}
                for h, rx in m["columns"].items():
                    v = cols.get(listing.header_key(h))
                    if v is None or not re.search(rx, self.normalize(v)):
                        return False
            if "pages_max" in m and not (isinstance(rec.get("pages"), int) and rec["pages"] <= m["pages_max"]):
                return False
            return True

        def ok(r):
            # `path_all` substrings must all be in the path; `if_title` regexes, when given, must match the title (one
            # of them); a title matching `unless_title` skips the rule in every tier.
            m = r["match"]
            return listed(m) and all(p in path for p in m.get("path_all", [])) and \
                (not m.get("if_title") or (bool(ttl) and any(re.search(x, ttl) for x in m["if_title"]))) and \
                not (bool(ttl) and any(re.search(x, ttl) for x in m.get("unless_title", [])))

        def labelled(r, text):
            return bool(text) and any(re.search(x, text) for x in r["match"].get("label", []))

        def named(r):
            m = r["match"]
            return (bool(path) and any(re.search(x, path) for x in m.get("name", []))) or \
                (bool(ttl) and any(re.search(x, ttl) for x in m.get("title", [])))

        def folder(r):
            m = r["match"]
            if not (m.get("path") or m.get("label") or m.get("name") or m.get("title")):
                return True
            return any(p in path for p in m.get("path", [])) or labelled(r, sec)

        tiers = [("hosted", hosted, lambda r: named(r) or folder(r)), ("kind", plain, lambda r: labelled(r, kd)),
                 ("name", plain, named), ("section", plain, folder)]
        first = None
        for signal, rules, hit in tiers:
            r = next((r for r in rules if ok(r) and hit(r)), None)
            if r is not None and r["confidence"] == "high":
                return self._hit(r, signal, spec, b, publisher)
            first = first or (r and (r, signal))
        declared_type = self.types.get(((kind or "").strip() or own or section).upper())
        if (self.body(spec) or {}).get("parent") == "SERC" and (declared_type or {}).get("body") == "SERC":
            type_id = declared_type["id"]
            return {"type": type_id, "rule": "serc.declared-type", "confidence": "low", "body": b,
                    "issuer": spec, "signal": "declared_type", "accepts": [type_id]}
        return self._hit(*first, spec, b, publisher) if first else None

    def normalise(self, kind, value, body=None):
        """A listing cell through a named normaliser (listing.NORMALISERS): text, date_day_first, docket (keys
        <BODY>:<number>/<SERIES>/<year>), party (names)."""
        return listing.normalise(kind, value, (self.body(body) or {}).get("code") or body, self.listing_headers.get("docket_series"))

    def file_type(self, url=None, content_type=None, head=None):
        """A listed file's type (taxonomy/file-types.json) from its URL or file name extension, the server's Content-Type
        and its first bytes (``head``, bytes). Returns {type, kind, route, by_extension, by_mime, by_magic, mismatch}:
        the magic bytes decide when they match one of the others, else the first that matched; ``mismatch`` lists the
        signals that disagree with the result (e.g. a .pdf link that serves an HTML page)."""
        return listing.file_type(self.file_types, url, content_type, head)

    def normalize_date(self, value):
        """A day-first date the text prints, as YYYY-MM-DD, or None (the `date_day_first` normaliser)."""
        return self.normalise("date_day_first", value)

    def normalize_docket(self, value, body=None):
        """Docket keys the text prints (<BODY>:<number>/<SERIES>/<year> when the body is known), the `docket` normaliser."""
        return self.normalise("docket", value, body)

    def normalize_party(self, value):
        """Party names the text prints, one each, in order (the `party` normaliser)."""
        return self.normalise("party", value)

    def url_hints(self, url, body=None):
        """What a URL's path and file name say for its body (rules/sources/<BODY>.json url_hints): docket, folder, role, year."""
        code = (self.body(body) or {}).get("code") or self.body_of_url(url)
        return listing.url_hints(url, self.url_hint_patterns.get(code), code)

    def header_field(self, header):
        """The standard listing field a printed column header names (rules/listing-headers.json), or None."""
        return listing.header_field(header, self.listing_headers)

    def source_spec(self, source_id, section=None):
        """The v2 section spec (rules/sources/<BODY>.json) of a crawl source id and listing section, or None."""
        return listing.spec_for(self.source_specs, source_id, section)

    def label(self, record, spec=None):
        """A listing record's label: {type, basis, confidence, evidence, issuer, publisher}.

        record: {url, title, section, body, source (crawl source id), columns, pages, sha256, kind, file_name}. The
        section spec (``spec``, else the record's source and section) gives the types the section accepts and its
        default. Order: a recorded correction (basis "correction"); a high-confidence rule whose type the section
        accepts ("rule:<id>"); the section's API category map ("api_category"); the section's default type
        ("section"); else no type ("none"). A low-confidence rule is never used: it is named in the evidence only."""
        rec = record or {}
        spec = spec or (self.source_spec(rec.get("source"), rec.get("section")) if rec.get("source") else None) or {}
        body = rec.get("body") or spec.get("body")
        code = (self.body(body) or {}).get("code") or self.body_of_url(rec.get("url"))
        lab = spec.get("label") or {}
        accepts = lab.get("accepts")
        publisher = spec.get("publisher") or self.publisher_of_url(rec.get("url")) or code
        evidence = []

        def out(type_id, basis, confidence, issuer=None):
            tb = (self.types.get(type_id) or {}).get("body") if type_id else None
            if type_id and not issuer:
                issuer = code if tb is not None and (tb == "SERC" or (self.body(code) or {}).get("parent") == tb) else tb
            return {"type": type_id, "basis": basis, "confidence": confidence, "evidence": evidence,
                    "issuer": issuer if type_id else None, "publisher": publisher}

        fix = self.correction(rec.get("sha256")) if rec.get("sha256") else None
        if fix and fix.get("correct"):
            evidence.append(f"correction {rec['sha256'][:12]}: {fix.get('reason', '')}".strip())
            return out(fix["correct"], "correction", "high")
        c = self.classify(rec.get("url"), rec.get("section"), body, kind=rec.get("kind"), title=rec.get("title"),
                          filename=rec.get("file_name"), record=rec)
        if c and c["confidence"] == "high":
            if accepts is None or c["type"] in accepts:
                evidence.append(f"rule {c['rule']} ({c['signal']})")
                return out(c["type"], "rule:" + c["rule"], "high", c.get("issuer"))
            evidence.append(f"rule {c['rule']} gave {c['type']}, which section {spec.get('id')} does not accept")
        elif c:
            evidence.append(f"rule {c['rule']} guessed {c['type']} at low confidence (not used)")
        cats = {listing.header_key(k): v for k, v in (lab.get("api_categories") or {}).items()}
        cat = listing.header_key((rec.get("meta") or {}).get("category") or rec.get("api_category"))
        if cats and cat in cats:
            evidence.append(f"api category {cat}")
            return out(cats[cat], "api_category", "high")
        if lab.get("default"):
            evidence.append(f"section {spec['id']} default")
            return out(lab["default"], "section", "high")
        return out(None, "none", None)

    def _hit(self, r, signal, spec, b, publisher=None):
        tb = (self.types.get(r["document_type"]) or {}).get("body") or r["body"]
        rolls_up = spec and (spec == tb or (self.body(spec) or {}).get("parent") == tb)
        issuer = tb if tb != r["body"] else (spec if rolls_up else tb)
        return {"type": r["document_type"], "rule": r["id"], "confidence": r["confidence"],
                "body": r["body"] if r.get("hosted") else b, "issuer": issuer, "signal": signal,
                **({"source_publisher": publisher} if publisher else {}),
                "accepts": r.get("accepts", [r["document_type"]])}

    def _rules_body(self, code):
        """A body code as the source rules know it: a body without rules of its own uses its parent's (KERC -> SERC)."""
        if code and code not in {r["body"] for r in self.source_rules}:
            return (self.body(code) or {}).get("parent") or code
        return code

    def correction(self, sha256, field="document_type"):
        """A recorded correction for a stored value, or None."""
        return self.corrections.get((sha256, field))

    @staticmethod
    def instrument_name_key(title):
        """A title as a name key: its last " · " segment, without quotes and punctuation, lower-cased."""
        t = str(title or "").split(" · ")[-1].lower().replace("&", " and ")
        return " ".join(re.sub(r"[^a-z0-9]+", " ", t).split())

    def instrument_of(self, sha256=None, url=None, title=None, body=None):
        """The instrument a document belongs to, or None: by its original's SHA-256, then its source URL, then (with
        ``body``) its exact title, for sites whose file URLs change between crawls. Adds ``matched_by``,
        ``status_group`` (in_force, draft, superseded, unknown) and ``members``: the keys of its family."""
        by = "sha256" if self._instrument_by.get(sha256 or "") else "url" if self._instrument_by.get(url or "") else None
        key = self._instrument_by.get(sha256 or "") or self._instrument_by.get(url or "")
        if not key and title and body:
            key = self._instrument_by_name.get(((self.body(body) or {}).get("code") or body, self.instrument_name_key(title)))
            by = "title" if key else None
        i = self.instruments.get(key) if key else None
        if not i:
            return None
        fam = i.get("family")
        members = sorted(k for k, x in self.instruments.items() if fam and x.get("family") == fam)
        return {**i, "matched_by": by, "status_group": (self.status(i.get("status")) or {}).get("group", "unknown"),
                "members": members}

    def expand(self, term):
        t = self.normalize((term or "").strip())
        return [e for e in self.glossary if self.normalize(e["term"]) == t]

    def priority(self, doc):
        """Selection priority from rules/selection.json. doc: type, year, status, cited_by, confidence."""
        t = self.types.get(doc.get("type") or "") or {}
        st = self.status(doc.get("status") or "") or {"group": "unknown"}
        for r in self.selection_rules:
            if "status_group" in r and st["group"] not in r["status_group"]:
                continue
            if "citation_class" in r and t.get("citation_class") not in r["citation_class"]:
                continue
            if "stage" in r and t.get("stage") not in r["stage"]:
                continue
            if "stage_not" in r and t.get("stage") in r["stage_not"]:
                continue
            if "type" in r and doc.get("type") not in r["type"]:
                continue
            if "type_not" in r and doc.get("type") in r["type_not"]:
                continue
            if r.get("type_missing") and doc.get("type") in self.types:
                continue
            y = doc.get("year") or 0
            if "year_min" in r and y < r["year_min"]:
                continue
            if "year_max" in r and (not y or y > r["year_max"]):
                continue
            if "cited_min" in r and (doc.get("cited_by") or 0) < r["cited_min"]:
                continue
            return r["priority"], r["reason"]
        return "P4", "No rule matched"


def _match_path(url, filename=None):
    """The URL path, decoded, plus the file a query names ('/whats-new/file?path=/a/b/Manual 2026.pdf' ->
    '/whats-new/file/Manual 2026.pdf': some sites serve every document through one script), plus a declared
    file name when the path does not already end with it."""
    u = urllib.parse.urlparse(url or "")
    path = urllib.parse.unquote(u.path)
    m = re.search(r"[^=&]*\.(pdf|docx?|xlsx?|zip)\b", urllib.parse.unquote(u.query), re.I)
    if m:
        path += "/" + m.group(0).split("/")[-1]
    name = re.split(r"[\\/]", (filename or "").strip())[-1]
    if name and not path.endswith("/" + name):
        path += "/" + name
    return path


def _split_label(label):
    """'<section> · <kind>' -> (section, kind); a plain label is the section with no kind."""
    parts = [p.strip() for p in (label or "").split("\u00b7")]
    parts = [p for p in parts if p]
    if len(parts) > 1:
        return " · ".join(parts[:-1]), parts[-1]
    return (parts[0] if parts else ""), ""


def assemble(root: Path = ROOT) -> dict:
    """Assemble the bundle from taxonomy/ and rules/ (what tools/build.py publishes to dist/)."""
    rd = lambda p: json.loads((root / p).read_text())
    return {
        "schema": "powerlex.taxonomy.v1",
        "bodies": rd("taxonomy/bodies.json")["bodies"],
        "document_types": rd("taxonomy/document-types.json")["document_types"],
        "question_vocabulary": rd("taxonomy/document-types.json")["question_vocabulary"],
        "citation_classes": rd("taxonomy/citation-classes.json")["citation_classes"],
        "statuses": rd("taxonomy/statuses.json")["statuses"],
        "instrument_kinds": rd("taxonomy/instrument-kinds.json"),
        "glossary": rd("taxonomy/glossary.json")["entries"],
        "spellings": rd("taxonomy/spellings.json")["spellings"],
        "instruments": rd("taxonomy/instruments.json"),
        "graph": rd("taxonomy/graph.json"),
        "dockets": rd("taxonomy/dockets.json"),
        # How a litigation document's head prints parties, bench (with the member register), hearing and next listing, per body.
        "litigation_headers": rd("taxonomy/litigation-headers.json"),
        # Workflow categories of petitions and their orders, the relief types they fall back on, and each category's fields.
        "petition_categories": rd("taxonomy/petition-categories.json"),
        # Ordered workflow steps (regulation, adjudication), the types and roles behind each, expected steps, cross-body flows.
        "workflows": rd("taxonomy/workflows.json"),
        # Map field-recipe field -> the type's required_fields it fills (coverage is measured through this, not by name).
        "recipe_field_crosswalk": rd("taxonomy/crosswalk/recipe-fields.json"),
        # Field definitions, usual location and printed labels (one definition for readers, coverage, gold set and model).
        "fields": rd("taxonomy/fields.json"),
        # File types a listing links to: extensions, MIME types, magic bytes, kind and processing route (24 Nov 2026).
        "file_types": rd("taxonomy/file-types.json"),
        # Typed if-present fields, Map requirement profiles and legally distinct field sets (one field contract).
        "field_contract": rd("taxonomy/field-contract.json"),
        # Words regulatory instruments print (headings, notification and gazette labels, commencement, AFC captions), for Map's readers.
        "instrument_grammar": rd("taxonomy/instrument-grammar.json"),
        # Cause lists: edition kinds per body, row fields and header words for Map's row reader, and the listing record.
        "cause_lists": rd("taxonomy/cause-lists.json"),
        # One recipe per document category: lead facts, sections and hidden panels for the page.
        "page_recipes": rd("taxonomy/page-recipes.json"),
        # Whole-document markers for types whose opening pages look alike (routing and typing checks).
        "type_markers": rd("taxonomy/type-markers.json"),
        # Field location priors, moved from powerlex-map (0.2.64). Relief types live in petition_categories.
        "location_priors": rd("taxonomy/location-priors.json"),
        # How bodies stand to each other (appeals, standards, operation): priors, never links between documents.
        "body_relations": rd("taxonomy/body-relations.json"),
        # Document templates per (type, body): the index only; each template is its own file (taxonomy/templates/).
        "templates": [{"type": t["type"], "body": t["body"], "documents": t["learned"]["documents"], "file": "taxonomy/templates/" + f.name}
                      for f in sorted((root / "taxonomy/templates").glob("*.json")) for t in [json.loads(f.read_text())]],
        # The corpus term dictionary per type: characteristic phrases and anchors (taxonomy/terms/, tools/mine_terms.py).
        "terms": [{"type": t["type"], "documents": t["documents"], "file": "taxonomy/terms/" + f.name}
                  for f in sorted((root / "taxonomy/terms").glob("*.json")) for t in [json.loads(f.read_text())]],
        # Relationships measured on the graph: per type (taxonomy/relations/types/) and per instrument (instruments.json).
        "relations": {"types": ["taxonomy/relations/types/" + f.name for f in sorted((root / "taxonomy/relations/types").glob("*.json"))],
                      "instruments": "taxonomy/relations/instruments.json"},
        "rules": {"source_rules": rd("rules/source-rules.json")["rules"], "selection": rd("rules/selection.json")["rules"],
                  "retrieval": rd("rules/retrieval.json"),
                  # Generated from rules/sources/<BODY>.json (tools/build.py also writes it to rules/crawl-sources.json).
                  "crawl_sources": listing.crawl_sources_v1(listing.source_files(root)),
                  # Section specs (v2): where, read, extract, label, download, schedule, expect per listing section.
                  "source_specs": listing.source_specs(listing.source_files(root)),
                  "url_hints": {f["body"]: f["url_hints"] for f in listing.source_files(root) if f.get("url_hints")},
                  # How a body's specs were last checked: verified_live (a replay of fresh listing pages) or verified_offline.
                  "source_verification": {f["body"]: f["verification"] for f in listing.source_files(root) if f.get("verification")},
                  # Cause lists, hearing schedules and case-status pages a body publishes that no section reads, and why.
                  "unread_listings": {f["body"]: f["unread_listings"] for f in listing.source_files(root) if f.get("unread_listings")},
                  "source_coverage": rd("rules/sources/coverage.json"),
                  "listing_headers": rd("rules/listing-headers.json"),
                  "record_type_labels": rd("rules/record-type-labels.json")["labels"],
                  "search_groups": rd("rules/search-groups.json")["groups"]},
        "corrections": [c for f in sorted((root / "corrections").glob("*.json")) for c in json.loads(f.read_text())["corrections"]],
        # Kept on record so a consumer that applied an earlier version's correction can undo it; never applied.
        "withdrawn_corrections": [c for f in sorted((root / "corrections").glob("*.json"))
                                  for c in json.loads(f.read_text()).get("withdrawn", [])],
    }


RECIPE_FIELD_SUFFIX = re.compile(r"(\.(?:source_context|literal))?(\.l\d+)?$")


def recipe_field_key(field_id: str) -> str:
    """A Map recipe field id as the crosswalk keys it: no profile prefix, no .source_context/.literal/.lN."""
    return RECIPE_FIELD_SUFFIX.sub("", re.sub(r"^[A-Za-z]+-\d+\.", "", field_id))


def recipe_field_targets(bundle: dict, type_id: str, field_id: str) -> "tuple[list, str]":
    """(required fields of type_id that the recipe field fills, how: listed | learned | same_name | unmapped)."""
    xw = (bundle.get("recipe_field_crosswalk") or {}).get("types", {}).get(type_id)
    key = recipe_field_key(field_id)
    if xw and key in xw["fields"]:
        return list(xw["fields"][key]), "listed"
    req = next((t.get("required_fields") or [] for t in bundle["document_types"] if t["id"] == type_id), [])
    m = re.match(r"learned\.(\w+)$", key)
    if m and m.group(1) in req:
        return [m.group(1)], "learned"
    last = key.split(".")[-1]
    if last in req:
        return [last], "same_name"
    return [], "unmapped"


@lru_cache(maxsize=4)
def load(path: "str | None" = None) -> Taxonomy:
    if path:
        return Taxonomy(json.loads(Path(path).read_text()))
    dist = ROOT / "powerlex-taxonomy.json"
    if dist.exists():
        return Taxonomy(json.loads(dist.read_text()))
    return Taxonomy(assemble())


def assert_known(tx: "Taxonomy", bodies=(), types=(), statuses=(), registry_roles=()):
    """Contract test helper for consumers: raise AssertionError listing every id the taxonomy does not know."""
    roles = {r for t in tx.types.values() for r in t.get("registry_roles", [])}
    bad = ([f"body {b!r}" for b in bodies if not tx.body(b)] + [f"type {t!r}" for t in types if t not in tx.types] +
           [f"status {s!r}" for s in statuses if not tx.status(s)] + [f"registry role {r!r}" for r in registry_roles if r not in roles])
    if bad:
        raise AssertionError(f"Unknown to powerlex-taxonomy {tx.version}: " + ", ".join(bad))
