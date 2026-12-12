# -*- coding: utf-8 -*-
"""Verifica o mapa canonico do projeto (MODULE-MAP.md) e o espelho no AGENTS.md.

Escopo:
  - cobertura: cada `src/*.py` do indice do Git aparece em exatamente UMA
    tabela das secoes A-F (secoes G-I sao informativas);
  - rotas: a tabela `## Rotas por tarefa` tem 4 colunas, ids kebab-case ASCII
    sem crases, sem repeticao, e os destinos dos links existem de verdade;
  - bloco curado: existe exatamente um par
    `<!-- code-map:begin -->` / `<!-- code-map:end -->`, curto, estavel
    (sem data, versao, hash ou caminho absoluto) e acionavel;
  - espelho: o bloco do AGENTS.md e identico ao do MODULE-MAP.md.

Modos:
  `python scripts/check_module_map.py`          verifica (nunca escreve)
  `python scripts/check_module_map.py --sync`   reespelha o bloco no AGENTS.md
              (idempotente; marcador invalido ou bloco do mapa invalido = FAIL
              sem escrever nada; o resto do AGENTS.md fica intocado)
  `--quiet` resume em uma linha.

Saida em UTF-8 explicito. Codigo 0 = PASS.
"""
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path, PurePosixPath

DEFAULT_ROOT = Path(__file__).resolve().parents[1]
SCOPED_SECTIONS = ("A", "B", "C", "D", "E", "F")
BEGIN = "<!-- code-map:begin -->"
END = "<!-- code-map:end -->"
BLOCK_MAX_CHARS = 900
BLOCK_REQUIRED = (
    "MODULE-MAP.md#rotas-por-tarefa",
    "scripts/check_module_map.py",
    "--sync",
    "linhas iniciais",
)
KEBAB = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
LINK = re.compile(r"\[[^\]]+\]\(([^)#]+)(?:#([^)]+))?\)")

# Orcamento de contexto: teto duro do prefixo estatico carregado em toda tarefa.
AGENTS_MAX_BYTES = 5000
STATIC_PREFIX_MAX_BYTES = 8000
# A partir deste tamanho, texto/codigo precisa de `.ignore` ou allowlist.
LARGE_FILE_BYTES = 200 * 1024
# Fontes proprias deliberadamente grandes: o agente precisa poder busca-las.
LARGE_FILE_ALLOWLIST = frozenset({
    "src/sig_app.py",
    "src/ffmpeg_tools_panel.py",
})
LARGE_TEXT_SUFFIXES = frozenset({
    ".py", ".pyi", ".md", ".txt", ".json", ".jsonl", ".yaml", ".yml",
    ".toml", ".ini", ".cfg", ".csv", ".tsv", ".html", ".css", ".js",
    ".ps1", ".bat", ".sh", ".spec", ".sql", ".xml", ".log",
})
IGNORE_NAME = ".ignore"
VOLATILE = (
    re.compile(r"\b\d{2}/\d{2}/\d{4}\b"),
    re.compile(r"\b\d{4}-\d{2}-\d{2}\b"),
    re.compile(r"\b\d{8}_\d{3}\b"),
    re.compile(r"sha256|md5", re.IGNORECASE),
    re.compile(r"\b[A-Za-z]:[\\/]"),
)


def read_text(path: Path) -> str:
    """Decodifica os bytes sem traduzir fim de linha (preserva CRLF e BOM)."""
    return path.read_bytes().decode("utf-8")


def git_sources(root: Path):
    """Arquivos `src/*.py` do working tree efetivo.

    Inclui rastreaveis E nao rastreados (respeitando o .gitignore) e descarta
    os que foram deletados do disco mas ainda constam no indice. Sem Git (ou
    fixture): vale o disco.
    """
    try:
        done = subprocess.run(
            ["git", "ls-files", "-z", "--cached", "--others", "--exclude-standard", "--", "src/*.py"],
            cwd=str(root),
            capture_output=True,
            check=False,
        )
    except OSError:
        done = None
    found = set()
    if done is not None and done.returncode == 0 and done.stdout:
        for item in done.stdout.split(b"\x00"):
            name = item.decode("utf-8", "replace")
            if name.endswith(".py") and (root / name).is_file():
                found.add(name)
    if not found:
        src = root / "src"
        if src.is_dir():
            found = {f"src/{p.name}" for p in src.glob("*.py") if p.is_file()}
    return sorted(found)


def map_entries(text: str):
    entries = {}
    section = None
    for line in text.splitlines():
        heading = re.match(r"## ([A-I])\.", line)
        if heading:
            section = heading.group(1)
            continue
        if section in SCOPED_SECTIONS:
            for name in re.findall(r"\|\s*`(src/[a-z0-9_]+\.py)`\s*\|", line):
                entries.setdefault(name, section)
    return entries


def duplicate_entries(text: str):
    """Repeticao dentro das tabelas A-F; citacao em anexo/prosa nao conta."""
    seen = {}
    section = None
    for line in text.splitlines():
        heading = re.match(r"## ([A-I])\.", line)
        if heading:
            section = heading.group(1)
            continue
        if section not in SCOPED_SECTIONS:
            continue
        for name in re.findall(r"\|\s*`(src/[a-z0-9_]+\.py)`\s*\|", line):
            seen[name] = seen.get(name, 0) + 1
    return {name: count for name, count in seen.items() if count > 1}


MARKER_LINE = re.compile(
    r"^[ \t]*(%s|%s)[ \t]*\r?$" % (re.escape(BEGIN), re.escape(END)),
    re.MULTILINE,
)


def _strip_leading_bom(text: str):
    """BOM no comeco do arquivo e aceito (e preservado); devolve offset base."""
    if text.startswith("\ufeff"):
        return text[1:], 1
    return text, 0


def locate_block(text: str):
    """Localiza o par valido de marcadores.

    Devolve (conteudo, inicio_do_BEGIN, inicio_do_END, problemas). Os offsets
    sao do par VALIDADO (linha isolada), nunca de uma mencao em prosa — quem
    for escrever no arquivo deve usar exatamente estes offsets.
    """
    body, base = _strip_leading_bom(text)
    begins = [m.start(1) + base for m in MARKER_LINE.finditer(body) if m.group(1) == BEGIN]
    ends = [m.start(1) + base for m in MARKER_LINE.finditer(body) if m.group(1) == END]
    if len(begins) != 1 or len(ends) != 1:
        return None, None, None, [
            f"marcador: esperado 1 begin e 1 end em linha isolada "
            f"(begin={len(begins)}, end={len(ends)})"
        ]
    if begins[0] >= ends[0]:
        return None, None, None, ["marcador: end antes do begin"]
    start, stop = begins[0], ends[0]
    return text[start + len(BEGIN):stop], start, stop, []


def extract_block(text: str):
    """Conteudo do bloco curado e problemas de marcador (sem offsets)."""
    content, _start, _stop, problems = locate_block(text)
    return content, problems


def resolve_inside(root: Path, target: str):
    """Resolve um link relativo ENRAIZADO no repositorio.

    Nega link absoluto, drive, backslash, esquema e qualquer `..` que escape
    da raiz. Devolve (path, erro); path so existe quando o destino e seguro.
    """
    if not target or "://" in target or target.startswith(("/", "\\")):
        return None, f"link absoluto proibido: {target}"
    if "\\" in target:
        return None, f"link com backslash proibido: {target}"
    if re.match(r"^[A-Za-z]:", target):
        return None, f"link com drive proibido: {target}"
    pure = PurePosixPath(target)
    if pure.is_absolute() or ".." in pure.parts:
        return None, f"link fora do repositorio proibido: {target}"
    base = root.resolve()
    candidate = (root / pure).resolve()
    try:
        candidate.relative_to(base)
    except ValueError:
        return None, f"link fora do repositorio proibido: {target}"
    return candidate, None


def slug(heading: str) -> str:
    value = heading.strip().lower()
    value = re.sub(r"[^\w\s-]", "", value, flags=re.UNICODE)
    return re.sub(r"\s+", "-", value)


def anchors(path: Path):
    text = read_text(path)
    return {slug(m.group(1)) for m in re.finditer(r"^#{1,6}\s+(.+?)\s*$", text, re.M)}


def routes_rows(text: str):
    parts = re.split(r"^## Rotas por tarefa\s*$", text, flags=re.M)
    if len(parts) < 2:
        return None
    body = re.split(r"^## ", parts[1], flags=re.M)[0]
    rows = []
    for line in body.splitlines():
        line = line.strip()
        if not line.startswith("|"):
            continue
        cells = [cell.strip() for cell in line.strip("|").split("|")]
        if all(set(cell) <= set("-: ") for cell in cells):
            continue
        rows.append(cells)
    return rows


def check_routes(root: Path, text: str, problems):
    rows = routes_rows(text)
    if rows is None:
        problems.append("rotas: secao '## Rotas por tarefa' ausente")
        return
    if len(rows) < 2:
        problems.append("rotas: tabela sem linhas")
        return
    header = rows[0]
    if len(header) != 4:
        problems.append(f"rotas: cabecalho com {len(header)} colunas (esperado 4)")
    seen = set()
    for row in rows[1:]:
        if len(row) != 4:
            problems.append(f"rotas: linha com {len(row)} colunas: {' | '.join(row)}")
            continue
        route_id = row[0]
        if "`" in route_id or not KEBAB.match(route_id):
            problems.append(f"rotas: id nao kebab-case ASCII: {route_id!r}")
        elif route_id in seen:
            problems.append(f"rotas: id duplicado: {route_id}")
        seen.add(route_id)
        for cell in row[2:4]:
            links = LINK.findall(cell)
            if not links:
                problems.append(f"rotas: rota {route_id} sem link relativo: {cell!r}")
                continue
            for target, anchor in links:
                path, error = resolve_inside(root, target)
                if error:
                    problems.append(f"rotas: {error}")
                    continue
                if not path.is_file():
                    problems.append(f"rotas: destino inexistente: {target}")
                elif anchor and slug(anchor) not in anchors(path):
                    problems.append(f"rotas: ancora inexistente: {target}#{anchor}")


def check_block(problems, label: str, text: str, *, full: bool):
    content, block_problems = extract_block(text)
    for problem in block_problems:
        problems.append(f"{label}: {problem}")
    if content is None:
        return None
    stripped = content.strip()
    if len(stripped) > BLOCK_MAX_CHARS:
        problems.append(f"{label}: bloco com {len(stripped)} caracteres (limite {BLOCK_MAX_CHARS})")
    if not full:
        return content
    for token in BLOCK_REQUIRED:
        if " ".join(token.split()) not in " ".join(content.split()):
            problems.append(f"{label}: bloco sem token obrigatorio {token!r}")
    for pattern in VOLATILE:
        if pattern.search(content):
            problems.append(f"{label}: bloco volatil ({pattern.pattern}): sem data, versao ou hash")
    return content


def validate_existing_coverage(root: Path, text: str, problems):
    sources = git_sources(root)
    entries = map_entries(text)
    if not entries:
        problems.append("cobertura: nenhuma entrada src/*.py nas secoes A-F")
        return
    for source in sources:
        if source not in entries:
            problems.append(f"ORFAO (sem secao A-F): {source}")
    for name, section in sorted(entries.items()):
        if name not in sources:
            problems.append(f"EXTRA (secao {section} cita arquivo fora do git): {name}")
    for name, count in sorted(duplicate_entries(text).items()):
        problems.append(f"DUPLICADO ({count}x em tabelas): {name}")


def normalize_newlines(text: str) -> str:
    return text.replace("\r\n", "\n").replace("\r", "\n")


def same_block(left: str, right: str) -> bool:
    """Bloco igual a menos de fim de linha (CRLF x LF).

    NAO usa .strip(): espaco em branco no comeco/fim e curadoria e conta.
    """
    return normalize_newlines(left) == normalize_newlines(right)


def detect_newline(text: str) -> str:
    return "\r\n" if "\r\n" in text else "\n"


def sync_agents(map_text: str, agents_path: Path, problems):
    """Reespelha o bloco do mapa no AGENTS.md. Escreve so se tudo for valido.

    Usa os OFFSETS do par validado (linha isolada) e preserva byte a byte tudo
    o que esta fora do bloco (BOM, fim de linha, espacos); dentro do bloco,
    usa a convencao de EOL do proprio arquivo.
    """
    content, _start, _stop, map_problems = locate_block(map_text)
    if content is None:
        problems.append(f"MODULE-MAP.md: {map_problems[0]}")
        return False
    raw = agents_path.read_bytes()
    agents_text = raw.decode("utf-8")
    current, begin_start, end_start, agents_problems = locate_block(agents_text)
    if current is None:
        problems.append(f"AGENTS: {agents_problems[0] if agents_problems else 'bloco ausente'}")
        return False
    if same_block(current, content):
        return False
    newline = detect_newline(agents_text)
    body = content.replace("\r\n", "\n").replace("\r", "\n").replace("\n", newline)
    head = agents_text[: begin_start + len(BEGIN)]
    tail = agents_text[end_start:]
    agents_path.write_bytes((head + body + tail).encode("utf-8"))
    return True


def versioned_files(root: Path):
    """Arquivos VERSIONAVEIS existentes no disco (`git ls-files`).

    Universo do orcamento de contexto: um checkout limpo tem exatamente estes.
    Artefatos de build (`dist/`, `build/`, `__pycache__/`, binarios) ficam de
    fora por dois motivos: nao existem no checkout limpo e o `.gitignore` ja os
    exclui da busca do harness.
    """
    try:
        done = subprocess.run(
            ["git", "ls-files", "-z"], cwd=str(root), capture_output=True, check=False
        )
    except OSError:
        done = None
    found = []
    if done is not None and done.returncode == 0:
        for item in done.stdout.split(b"\x00"):
            name = item.decode("utf-8", "replace")
            if name and (root / name).is_file():
                found.append(name)
        return found
    return [p for p in working_tree_files(root)]


def working_tree_files(root: Path):
    """Arquivos existentes do working tree efetivo (rastreados + nao rastreados)."""
    try:
        done = subprocess.run(
            ["git", "ls-files", "-z", "--cached", "--others", "--exclude-standard"],
            cwd=str(root), capture_output=True, check=False,
        )
    except OSError:
        done = None
    files = []
    if done is not None and done.returncode == 0:
        for item in done.stdout.split(b"\x00"):
            name = item.decode("utf-8", "replace")
            if name and (root / name).is_file():
                files.append(name)
        return files
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d != ".git"]
        for name in filenames:
            files.append(str((Path(dirpath) / name).relative_to(root)).replace("\\", "/"))
    return files


def _ignore_matches(root: Path, candidates):
    """Quais candidatos o `.ignore` cobre, usando o proprio motor de glob do Git.

    A medicao roda num repositorio scratch (TemporaryDirectory exclusivo) que
    usa o `.ignore` como `core.excludesFile` e NAO tem `.gitignore`: no repo
    real, uma negacao `!` do `.gitignore` vence o `core.excludesFile` e
    mascararia a cobertura (falso negativo). O glob nao e reimplementado.
    """
    ignore = root / IGNORE_NAME
    if not ignore.is_file() or not candidates:
        return set(), []
    scratch = tempfile.mkdtemp(prefix="ignore-probe-")
    try:
        subprocess.run(["git", "init", "--quiet"], cwd=scratch, capture_output=True, check=False)
        payload = b"".join(c.encode("utf-8") + b"\x00" for c in candidates)
        done = subprocess.run(
            ["git", "-c", f"core.excludesFile={ignore.resolve()}",
             "check-ignore", "--no-index", "--stdin", "-z"],
            cwd=scratch, input=payload, capture_output=True, check=False,
        )
        if done.returncode not in (0, 1):
            return set(), [
                ".ignore: git check-ignore falhou: "
                f"{done.stderr.decode('utf-8', 'replace').strip()}"
            ]
        return {m.decode("utf-8", "replace") for m in done.stdout.split(b"\x00") if m}, []
    finally:
        shutil.rmtree(scratch, ignore_errors=True)


def check_agents_size(root: Path):
    path = root / "AGENTS.md"
    if not path.is_file():
        return ["AGENTS.md ausente na raiz"]
    size = path.stat().st_size
    if size > AGENTS_MAX_BYTES:
        return [f"AGENTS.md com {size} bytes (teto {AGENTS_MAX_BYTES})"]
    return []


def check_ignore_present(root: Path):
    if not (root / IGNORE_NAME).is_file():
        return [f"{IGNORE_NAME} ausente na raiz (busca do harness nao tem o que respeitar)"]
    return []


def ignore_patterns(root: Path):
    """Padroes efetivos do .ignore, na ordem, sem comentarios/linhas vazias."""
    text = read_text(root / IGNORE_NAME)
    patterns = []
    for line in text.replace("\r\n", "\n").split("\n"):
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        patterns.append(stripped)
    return patterns


def _is_large_text(path: Path) -> bool:
    if path.suffix.lower() in LARGE_TEXT_SUFFIXES:
        return True
    try:
        with path.open("rb") as handle:
            chunk = handle.read(4096)
    except OSError:
        return False
    return b"\x00" not in chunk


def check_large_files(root: Path):
    """Texto/codigo grande VERSIONAVEL precisa de `.ignore` ou allowlist.

    Universo = `budget_universe`: versionaveis + arquivos novos do trabalho.
    Nunca o disco inteiro: num checkout limpo `dist/`, `build/`, `__pycache__` e
    binarios nao existem (e o `.gitignore` ja os tira da busca do harness),
    entao o gate nao pode exigir um build para passar.
    """
    problems = []
    files = budget_universe(root)
    candidates = []
    for name in files:
        path = root / name
        try:
            if path.stat().st_size < LARGE_FILE_BYTES:
                continue
        except OSError:
            continue
        if name in LARGE_FILE_ALLOWLIST:
            continue
        if not _is_large_text(path):
            continue
        candidates.append(name)
    nested_agents = [
        name for name in files
        if "/" in name and name.rsplit("/", 1)[-1].lower() in ("agents.md", "claude.md")
    ]
    for name in nested_agents:
        if name not in candidates:
            candidates.append(name)
    if not candidates:
        return problems
    covered, ignore_problems = _ignore_matches(root, candidates)
    problems.extend(ignore_problems)
    for name in candidates:
        if name in covered:
            continue
        kind = "AGENTS/CLAUDE fora da raiz" if name in nested_agents else "arquivo grande"
        problems.append(f"{kind} sem cobertura no {IGNORE_NAME}: {name}")
    return problems


def budget_universe(root: Path):
    """Versionaveis + arquivos novos do trabalho (nao rastreados e nao ignorados)."""
    files = versioned_files(root)
    seen = set(files)
    for name in working_tree_files(root):
        if name not in seen:
            files.append(name)
            seen.add(name)
    return files


def disk_files(root: Path):
    """Todo arquivo existente no disco (sem .git): universo do check de padrao morto."""
    files = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d != ".git"]
        for name in filenames:
            files.append(str((Path(dirpath) / name).relative_to(root)).replace("\\", "/"))
    return files


def _matched_patterns(root: Path, ignore: Path, covered):
    """Padroes do `.ignore` que efetivamente casaram, por arquivo coberto."""
    scratch = tempfile.mkdtemp(prefix="ignore-dead-")
    try:
        subprocess.run(["git", "init", "--quiet"], cwd=scratch, capture_output=True, check=False)
        payload = b"".join(c.encode("utf-8") + b"\x00" for c in sorted(covered))
        done = subprocess.run(
            ["git", "-c", f"core.excludesFile={ignore.resolve()}",
             "check-ignore", "--no-index", "--stdin", "-v", "-z"],
            cwd=scratch, input=payload, capture_output=True, check=False,
        )
        fields = [f.decode("utf-8", "replace") for f in done.stdout.split(b"\x00") if f]
        # com -v o Git emite 4 campos por casamento: fonte, linha, padrao, arquivo
        return {fields[i + 2] for i in range(0, len(fields) - 3, 4)}
    finally:
        shutil.rmtree(scratch, ignore_errors=True)


def _pattern_matches_any(ignore: Path, pattern: str, universe):
    """O padrao, sozinho, casa com algum arquivo do universo? (git decide)."""
    scratch = tempfile.mkdtemp(prefix="ignore-one-")
    try:
        subprocess.run(["git", "init", "--quiet"], cwd=scratch, capture_output=True, check=False)
        probe = Path(scratch) / "one.ignore"
        probe.write_text(pattern + "\n", encoding="utf-8")
        payload = b"".join(c.encode("utf-8") + b"\x00" for c in universe)
        done = subprocess.run(
            ["git", "-c", f"core.excludesFile={probe}",
             "check-ignore", "--no-index", "--stdin", "-z"],
            cwd=scratch, input=payload, capture_output=True, check=False,
        )
        return any(done.stdout.split(b"\x00")), done.returncode in (0, 1)
    finally:
        shutil.rmtree(scratch, ignore_errors=True)


def check_ignore_patterns(root: Path):
    """Padrao do `.ignore` que nao casa com NENHUM arquivo do disco e padrao morto.

    Duas fases: (1) uma passada descobre quais padroes VENCEM para algum arquivo;
    (2) um padrao que nao vence nada pode estar apenas perdendo para um padrao
    mais amplo (`*.zip` perde para `build/`), entao ele e testado sozinho. O glob
    e sempre do Git; nada e reimplementado.
    """
    ignore = root / IGNORE_NAME
    if not ignore.is_file():
        return [f"{IGNORE_NAME} ausente na raiz"]
    patterns = ignore_patterns(root)
    if not patterns:
        return [f"{IGNORE_NAME} sem padroes efetivos"]
    universe = [p for p in budget_universe(root) if p != IGNORE_NAME]
    if not universe:
        return []
    covered, problems = _ignore_matches(root, universe)
    if problems:
        return problems
    if not covered:
        return [f"{IGNORE_NAME}: nenhum padrao casa com arquivo existente: {p}" for p in patterns]
    winners = _matched_patterns(root, ignore, covered)
    dead = []
    for pattern in patterns:
        if pattern in winners:
            continue
        if _pattern_matches_any(ignore, pattern, universe)[0]:
            continue
        dead.append(pattern)
    return [f"{IGNORE_NAME}: padrao sem alvo existente: {p}" for p in dead]


def nested_ignore_files(root: Path):
    """Arquivos `.ignore` fora da raiz (no disco, sem `.git`)."""
    found = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d != ".git"]
        if IGNORE_NAME in filenames:
            rel = str((Path(dirpath) / IGNORE_NAME).relative_to(root)).replace("\\", "/")
            if rel != IGNORE_NAME:
                found.append(rel)
    return sorted(found)


def _nested_negations(root: Path):
    """(rel do .ignore filho, [negacoes `!`]) para cada filho que tem `!`."""
    found = []
    for rel in nested_ignore_files(root):
        try:
            text = read_text(root / rel)
        except OSError:
            continue
        negations = []
        for line in text.replace("\r\n", "\n").split("\n"):
            stripped = line.strip()
            if not stripped or stripped.startswith("#"):
                continue
            if stripped.startswith("!") and stripped != "!":
                negations.append(stripped)
        if negations:
            found.append((rel, negations))
    return found


def _nested_guides(root: Path):
    """Guias aninhados (AGENTS.md/CLAUDE.md fora da raiz) no disco."""
    guides = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d != ".git"]
        for name in filenames:
            if name.lower() in ("agents.md", "claude.md"):
                rel = str((Path(dirpath) / name).relative_to(root)).replace("\\", "/")
                if "/" in rel:
                    guides.append(rel)
    return sorted(guides)


def _rg_visible_files(root: Path):
    """Arquivos que a busca enxerga (`rg --files` respeita `.ignore` filho).

    Devolve (visiveis, problemas). Sem `rg` ou com falha, fail-closed: nada
    garante que o guia continua oculto, entao reprova sem afirmar.
    """
    creation = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    kwargs = {"creationflags": creation} if creation else {}
    try:
        done = subprocess.run(
            ["rg", "--no-config", "--files"],
            cwd=str(root), capture_output=True, check=False, **kwargs,
        )
    except OSError:
        return None, ["busca: `rg` indisponivel para conferir .ignore aninhado (fail-closed)"]
    if done.returncode not in (0, 1):
        detail = done.stderr.decode("utf-8", "replace").strip()
        return None, [f"busca: `rg --files` falhou ({detail or done.returncode}) (fail-closed)"]
    visible = {
        line.replace("\\", "/")
        for line in done.stdout.decode("utf-8", "replace").splitlines()
        if line
    }
    return visible, []


def check_nested_ignore_negations(root: Path):
    """So reprova o guia EFETIVAMENTE reaberto por `!` no `.ignore` filho.

    A cobertura usa so o `.ignore` da raiz (`core.excludesFile`) e nao
    enxerga a hierarquia que a busca respeita (o filho vence o pai). Havendo
    `!` em filho, a decisao vem de UMA chamada em lote ao `rg --files` (o
    mesmo motor da busca): guia coberto-na-raiz mas listado pelo `rg` esta
    reaberto e reprova citando o caminho; `!` que nao reabre nada (alvo
    irrelevante, ou `!X` cancelado por `X` adiante no mesmo arquivo) passa.
    """
    if not _nested_negations(root):
        return []
    guides = _nested_guides(root)
    if not guides:
        return []
    covered, ignore_problems = _ignore_matches(root, guides)
    if ignore_problems:
        return list(ignore_problems)
    at_risk = [guide for guide in guides if guide in covered]
    if not at_risk:
        return []
    visible, rg_problems = _rg_visible_files(root)
    if rg_problems:
        return list(rg_problems)
    return [
        f"{guide}: guia oculto no .ignore da raiz reaberto por `!` em "
        f".ignore aninhado (a busca lista este arquivo)"
        for guide in at_risk
        if guide in visible
    ]


def run(root: Path, *, quiet: bool, do_sync: bool) -> int:
    problems = []
    for name in ("MODULE-MAP.md", "AGENTS.md"):
        path = root / name
        if not path.is_file():
            problems.append(f"arquivo ausente: {name}")
    if problems:
        return report(problems, quiet and not do_sync, 0)

    map_text = read_text(root / "MODULE-MAP.md")
    if re.search("[\u00c3\u00c2]", map_text):
        return report(["MODULE-MAP.md com bytes corrompidos (encoding)"], quiet, 0)

    validate_existing_coverage(root, map_text, problems)
    check_routes(root, map_text, problems)
    map_block = check_block(problems, "MODULE-MAP.md", map_text, full=True)
    if map_block is None:
        return report(problems, quiet and not do_sync, 0)  # nao escreve com bloco invalido
    agents_content = check_block(problems, "AGENTS.md", read_text(root / "AGENTS.md"), full=False)
    # Orcamento de contexto e busca do harness (check-only, fail-closed).
    problems.extend(check_agents_size(root))
    problems.extend(check_ignore_present(root))
    if (root / IGNORE_NAME).is_file():
        problems.extend(check_large_files(root))
        problems.extend(check_ignore_patterns(root))
        problems.extend(check_nested_ignore_negations(root))
    if problems:
        return report(problems, quiet and not do_sync, 0)

    if do_sync:
        changed = sync_agents(map_text, root / "AGENTS.md", problems)
        if problems:
            return report(problems, False, 0)
        agents_block, _ = extract_block(read_text(root / "AGENTS.md"))
        if not same_block(agents_block or "", map_block):
            return report(["AGENTS.md: espelho diferente do bloco do mapa (rode --sync)"], False, 0)
        if not quiet:
            print(f"PASS: check_module_map sync agentes_atualizado={'sim' if changed else 'nao'}")
        else:
            print(f"PASS: check_module_map sync ({'atualizado' if changed else 'sem mudanca'})")
        return 0

    agents_block, _ = extract_block(read_text(root / "AGENTS.md"))
    if not same_block(agents_block or "", map_block):
        problems.append("AGENTS.md: espelho diferente do bloco do mapa (rode --sync)")
    if problems:
        return report(problems, quiet, len(git_sources(root)))
    if quiet:
        print(f"PASS: check_module_map ({len(git_sources(root))} fontes)")
    else:
        print(f"PASS: {len(git_sources(root))} fontes de src/ cobertas nas secoes A-F, "
              f"rotas validas, bloco estavel e espelho identico.")
    return 0


def report(problems, quiet: bool, count: int) -> int:
    if quiet:
        print(f"FAIL: check_module_map ({len(problems)} problemas: {problems[0]})")
        return 1
    print("FAIL: mapa fora de sincronia:")
    for problem in problems:
        print(f"  - {problem}")
    return 1


def main() -> int:
    argv = sys.argv[1:]
    sync = "--sync" in argv
    quiet = "--quiet" in argv
    root = DEFAULT_ROOT
    if "--root" in argv:
        index = argv.index("--root")
        try:
            root = Path(argv[index + 1]).resolve()
        except IndexError:
            print("FAIL: --root exige um caminho")
            return 2
    return run(root, quiet=quiet, do_sync=sync)


if __name__ == "__main__":
    sys.exit(main())
