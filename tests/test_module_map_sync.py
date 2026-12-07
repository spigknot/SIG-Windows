# -*- coding: utf-8 -*-
"""Contrato do mapa canonico: rotas, bloco curado e espelho no AGENTS.md.

Cobre o MAPA REAL (roda dentro de `release.py tests`) e as mutacoes em
FIXTURE temporaria (nunca toca o indice real do repositorio).
"""

from __future__ import annotations

import difflib
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

from check_module_map import extract_block, locate_block  # noqa: E402

CHECKER = ROOT / "scripts" / "check_module_map.py"
MAP = ROOT / "MODULE-MAP.md"
AGENTS = ROOT / "AGENTS.md"

BEGIN = "<!-- code-map:begin -->"
END = "<!-- code-map:end -->"
MAX_BLOCK_CHARS = 900
KEBAB = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
ROUTE_LINK = re.compile(r"\[[^\]]+\]\(([^)]+)\)")


def normalize(text: str) -> str:
    return text.replace("\r\n", "\n").replace("\r", "\n")


def as_block(block: str) -> str:
    """Garante que o conteudo termine em newline (marcadores em linha propria)."""
    return block if block.endswith("\n") else block + "\n"


def _git(root: Path, *args: str) -> None:
    subprocess.run(
        ["git", *args],
        cwd=str(root),
        capture_output=True,
        check=False,
    )


def _git_available(root: Path) -> bool:
    done = subprocess.run(
        ["git", "--version"], cwd=str(root), capture_output=True, check=False
    )
    return done.returncode == 0


def extract_block(text: str) -> tuple[str, list[str]]:
    """Devolve (conteudo do bloco, problemas de marcador)."""
    problems: list[str] = []
    begins = [m.start() for m in re.finditer(re.escape(BEGIN), text)]
    ends = [m.start() for m in re.finditer(re.escape(END), text)]
    if len(begins) != 1 or len(ends) != 1:
        problems.append(f"bloco deve ter 1 begin e 1 end (begin={len(begins)}, end={len(ends)})")
        return "", problems
    if begins[0] >= ends[0]:
        problems.append("marcador end aparece antes do begin")
        return "", problems
    return text[begins[0] + len(BEGIN):ends[0]], problems


def routes_rows(text: str) -> list[list[str]]:
    section = re.split(r"^## Rotas por tarefa\s*$", text, flags=re.M)
    if len(section) < 2:
        return []
    body = re.split(r"^## ", section[1], flags=re.M)[0]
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


def run_checker(root: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, str(CHECKER), "--root", str(root), *args],
        cwd=str(root),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )


class RealMapTests(unittest.TestCase):
    """Roda sobre os arquivos de verdade do repositorio."""

    def test_real_map_and_agents_pass_the_checker(self):
        result = run_checker(ROOT, "--quiet")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("PASS: check_module_map", result.stdout)

    def test_routes_section_has_four_columns_and_stable_ids(self):
        rows = routes_rows(MAP.read_bytes().decode("utf-8"))
        self.assertGreater(len(rows), 5, "rotas ausentes ou curtas")
        header = rows[0]
        self.assertEqual(len(header), 4, header)
        seen = set()
        for row in rows[1:]:
            self.assertEqual(len(row), 4, row)
            route_id = row[0]
            self.assertRegex(route_id, KEBAB, row)
            self.assertNotIn("`", route_id)
            self.assertNotIn(route_id, seen, f"rota duplicada: {route_id}")
            seen.add(route_id)
            for cell in row[2:]:
                links = ROUTE_LINK.findall(cell)
                self.assertTrue(links, f"rota sem link: {row}")
                for target in links:
                    relative = target.split("#", 1)[0]
                    self.assertFalse(
                        relative.startswith("/") or "://" in relative,
                        f"link precisa ser relativo: {target}",
                    )
                    self.assertTrue((ROOT / relative).exists(), f"destino ausente: {target}")

    def test_routes_table_starts_near_the_top(self):
        lines = normalize(MAP.read_bytes().decode("utf-8")).splitlines()
        self.assertLess(lines.index("## Rotas por tarefa"), 20, "tabela precisa ficar no topo")
        self.assertLessEqual(len(routes_rows("\n".join(lines))), 40, "tabela acima de 40 linhas")

    def test_curated_block_is_short_stable_and_actionable(self):
        content, problems = extract_block(MAP.read_bytes().decode("utf-8"))
        self.assertEqual(problems, [])
        self.assertLessEqual(len(content.strip()), MAX_BLOCK_CHARS)
        self.assertIn("MODULE-MAP.md#rotas-por-tarefa", content)
        self.assertIn("scripts/check_module_map.py", content)
        self.assertIn("--sync", content)
        self.assertIn("linhas", content)
        self.assertIn("iniciais", content)
        self.assertIsNone(re.search(r"\b\d{4}-\d{2}-\d{2}\b", content))
        self.assertIsNone(re.search(r"\b\d{8}_\d{3}\b", content))
        self.assertIsNone(re.search(r"sha256|md5", content, re.I))
        self.assertNotIn("mantra", content.lower())

    def test_agents_mirrors_the_block_verbatim(self):
        map_block, map_problems = extract_block(MAP.read_bytes().decode("utf-8"))
        agents_block, agents_problems = extract_block(AGENTS.read_bytes().decode("utf-8"))
        self.assertEqual(map_problems, [])
        self.assertEqual(agents_problems, [])
        diff = "\n".join(
            difflib.unified_diff(
                map_block.splitlines(),
                agents_block.splitlines(),
                "MODULE-MAP.md",
                "AGENTS.md",
                lineterm="",
            )
        )
        self.assertEqual(normalize(map_block), normalize(agents_block), diff)

    def test_agents_stays_close_to_its_baseline_size(self):
        lines = normalize(AGENTS.read_bytes().decode("utf-8")).splitlines()
        self.assertLessEqual(len(lines), 80, "AGENTS.md cresceu demais; bloco deve ser curto")

    def test_routing_readme_relative_links_resolve(self):
        readme = ROOT / "docs" / "agents" / "README.md"
        text = normalize(readme.read_bytes().decode("utf-8"))
        targets = re.findall(r"\[[^\]]+\]\(([^)]+)\)", text)
        self.assertTrue(targets, "README de roteamento sem links")
        for target in targets:
            if "://" in target or target.startswith("#"):
                continue
            relative, _, anchor = target.partition("#")
            path = (readme.parent / relative).resolve()
            self.assertTrue(path.is_file(), f"destino ausente no README: {target}")
            if anchor:
                headings = {
                    re.sub(r"\s+", "-", re.sub(r"[^\w\s-]", "", line.strip().lower(), flags=re.UNICODE))
                    for line in normalize(path.read_bytes().decode("utf-8")).splitlines()
                    if line.startswith("#")
                    for line in [line.lstrip("# ")]
                }
                self.assertIn(anchor, headings, f"ancora ausente: {target}")


class FixtureTests(unittest.TestCase):
    """Muta no fixture: o indice real nunca e alterado."""

    def setUp(self):
        self._temporary = tempfile.TemporaryDirectory()
        self.root = Path(self._temporary.name)
        self.addCleanup(self._temporary.cleanup)
        self.block = (
            "Mapa: [MODULE-MAP.md](MODULE-MAP.md#rotas-por-tarefa) — leia só as ~40 "
            "linhas iniciais e abra o arquivo dono e a prova.\n\n"
            "Manutenção: `python scripts/check_module_map.py` e "
            "`python scripts/check_module_map.py --sync`.\n"
        )
        self.write_tree()

    def write_tree(self):
        (self.root / "src").mkdir()
        (self.root / "src" / "alpha.py").write_text('"""Dono de alpha."""\n', encoding="utf-8")
        (self.root / "tests").mkdir()
        (self.root / "tests" / "test_alpha.py").write_text("def test_x():\n    pass\n", encoding="utf-8")
        # o gate de economia de contexto tambem exige `.ignore` com padrao vivo
        (self.root / "build").mkdir()
        (self.root / "build" / "saida.log").write_text("x", encoding="utf-8")
        (self.root / ".ignore").write_text("build/\n", encoding="utf-8")
        self.write_map(self.block)
        self.write_agents(
            f"# Instrucoes\n\nRegras alheias intactas.\n\n{BEGIN}\n{as_block(self.block)}{END}\n\n## Gates\n\nnada muda aqui.\n"
        )

    def map_text(self, block: str, *, route_target: str = "tests/test_alpha.py") -> str:
        return (
            "# MODULE-MAP\n\n## Rotas por tarefa\n\n"
            "| id | pedido/sinonimos | primeiro arquivo | prova/teste ou guia |\n"
            "|---|---|---|---|\n"
            f"| alpha | alpha | [src/alpha.py](src/alpha.py) | [prova]({route_target}) |\n\n"
            "## A. Janela\n\n"
            "| Arquivo | Porte | Responsabilidade |\n|---|---:|---|\n"
            "| `src/alpha.py` | 1 | Dono de alpha. |\n\n"
            "## Manutencao\n\n"
            f"{BEGIN}\n{as_block(block)}{END}\n"
        )

    def write_map(self, block: str, *, route_target: str = "tests/test_alpha.py"):
        (self.root / "MODULE-MAP.md").write_text(
            self.map_text(block, route_target=route_target), encoding="utf-8"
        )

    def write_agents(self, text: str):
        (self.root / "AGENTS.md").write_text(text, encoding="utf-8")

    def write_agents_bytes(self, data: bytes):
        (self.root / "AGENTS.md").write_bytes(data)

    def test_fixture_baseline_passes(self):
        result = run_checker(self.root, "--quiet")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_drift_in_mirror_fails_and_does_not_write(self):
        self.write_agents(f"# Instrucoes\n\n{BEGIN}\nconteudo divergente\n{END}\n")
        agents_before = (self.root / "AGENTS.md").read_bytes()
        result = run_checker(self.root, "--quiet")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("espelho", (result.stdout + result.stderr).lower())
        self.assertEqual((self.root / "AGENTS.md").read_bytes(), agents_before)

    def test_sync_repairs_valid_textual_drift_preserving_everything_else(self):
        head = "# Instrucoes\n\nRegras alheias intactas.\n\n"
        tail = "\n## Gates\n\nnada muda aqui.\n"
        self.write_agents(f"{head}{BEGIN}\nvelho e diferente\n{END}{tail}")
        result = run_checker(self.root, "--sync")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        synced = (self.root / "AGENTS.md").read_text(encoding="utf-8")
        self.assertIn(normalize(self.block).strip(), normalize(synced))
        self.assertTrue(synced.startswith(head))
        self.assertTrue(synced.endswith(tail))
        first = (self.root / "AGENTS.md").read_bytes()
        second = run_checker(self.root, "--sync")
        self.assertEqual(second.returncode, 0, second.stdout + second.stderr)
        self.assertEqual((self.root / "AGENTS.md").read_bytes(), first)

    def test_sync_preserves_crlf_outside_the_block(self):
        body = (
            "# Instrucoes\r\n\r\nRegras alheias intactas.\r\n\r\n"
            + BEGIN + "\r\nvelho\r\n" + END + "\r\n\r\n## Gates\r\n\r\nnada muda aqui.\r\n"
        ).encode("utf-8")
        self.write_agents_bytes(body)
        result = run_checker(self.root, "--sync")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        raw = (self.root / "AGENTS.md").read_bytes()
        self.assertIn(b"Regras alheias intactas.\r\n", raw)
        self.assertIn(b"## Gates\r\n", raw)
        self.assertTrue(raw.endswith(b"nada muda aqui.\r\n"))
        self.assertNotIn(b"\n\n\n", raw)
        self.assertIn(self.block.strip().splitlines()[0].encode("utf-8"), raw)

    def test_sync_preserves_bom(self):
        body = (
            b"\xef\xbb\xbf# Instrucoes\n\n"
            + BEGIN.encode("utf-8") + b"\nvelho\n" + END.encode("utf-8") + b"\n"
        )
        self.write_agents_bytes(body)
        result = run_checker(self.root, "--sync")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        raw = (self.root / "AGENTS.md").read_bytes()
        self.assertTrue(raw.startswith(b"\xef\xbb\xbf# Instrucoes\n"))
        self.assertEqual(raw.count(b"\xef\xbb\xbf"), 1)

    def test_sync_is_noop_when_only_eol_differs(self):
        crlf_block = normalize(as_block(self.block)).replace("\n", "\r\n")
        self.write_agents_bytes(
            ("# Instrucoes\r\n\r\n" + BEGIN + "\r\n" + crlf_block + END + "\r\n").encode("utf-8")
        )
        before = (self.root / "AGENTS.md").read_bytes()
        result = run_checker(self.root, "--sync")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual((self.root / "AGENTS.md").read_bytes(), before)

    def test_invalid_markers_abort_both_modes_without_writing(self):
        for mode in ("--quiet", "--sync"):
            with self.subTest(mode=mode):
                broken = f"# Instrucoes\n\n{BEGIN}\nmetade\n"
                self.write_agents(broken)
                result = run_checker(self.root, mode)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("marcador", (result.stdout + result.stderr).lower())
                self.assertEqual((self.root / "AGENTS.md").read_text(encoding="utf-8"), broken)

    def test_route_with_missing_destination_fails(self):
        self.write_map(self.block, route_target="tests/test_fantasma.py")
        result = run_checker(self.root, "--quiet")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("destino", (result.stdout + result.stderr).lower())

    def test_route_with_broken_anchor_fails(self):
        self.write_map(self.block, route_target="tests/test_alpha.py#nao-existe")
        result = run_checker(self.root, "--quiet")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("ancora", (result.stdout + result.stderr).lower())

    def test_block_with_date_or_version_fails(self):
        polluted = self.block + "\nAtualizado em 06/12/2026.\n"
        self.write_map(polluted)
        self.write_agents(f"{BEGIN}\n{polluted}\n{END}\n")
        result = run_checker(self.root, "--quiet")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("volatil", (result.stdout + result.stderr).lower())

    def test_overlong_block_fails(self):
        long_block = self.block + ("enchimento " * 100)
        self.write_map(long_block)
        self.write_agents(f"{BEGIN}\n{long_block}\n{END}\n")
        result = run_checker(self.root, "--quiet")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("900", result.stdout + result.stderr)

    def test_route_id_with_backticks_fails(self):
        text = self.map_text(self.block).replace("| alpha | alpha |", "| `alpha` | alpha |")
        (self.root / "MODULE-MAP.md").write_text(text, encoding="utf-8")
        result = run_checker(self.root, "--quiet")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("kebab", (result.stdout + result.stderr).lower())

    def test_sync_ignores_marker_mentions_in_prose(self):
        """Mencao do marcador em prosa nao pode deslocar o recorte do sync."""
        head = f"# Instrucoes\n\nExemplo de marcador: {BEGIN} dentro da prosa.\n\n"
        tail = "\n## Gates\n\nnada muda aqui.\n"
        self.write_agents(f"{head}{BEGIN}\nvelho\n{END}{tail}")
        result = run_checker(self.root, "--sync")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        synced = (self.root / "AGENTS.md").read_text(encoding="utf-8")
        self.assertIn(f"Exemplo de marcador: {BEGIN} dentro da prosa.", synced)
        self.assertTrue(synced.startswith(head))
        self.assertTrue(synced.endswith(tail))
        self.assertEqual(synced.count(BEGIN), 2)  # a mencao + o marcador real
        self.assertIn(normalize(as_block(self.block)).strip(), normalize(synced))

    def test_sync_uses_validated_offsets_not_first_raw_match(self):
        """BEGIN em prosa antes do bloco real + bloco real divergente: repara só o real."""
        self.write_agents(
            f"# Instrucoes\n\n{BEGIN} mencionado na abertura.\n\n"
            f"{BEGIN}\nconteudo errado\n{END}\n"
        )
        result = run_checker(self.root, "--sync")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        synced = normalize((self.root / "AGENTS.md").read_text(encoding="utf-8"))
        self.assertIn(f"{BEGIN} mencionado na abertura.", synced)
        self.assertNotIn("conteudo errado", synced)
        self.assertIn(normalize(as_block(self.block)).strip(), synced)

    def test_sync_preserves_leading_and_trailing_whitespace_inside_the_block(self):
        """Curadoria com linha em branco no fim do bloco nao e achatada por .strip()."""
        curated = "\n" + as_block(self.block) + "\n"
        self.write_map(curated)
        map_block, _b, _e, map_problems = locate_block(
            (self.root / "MODULE-MAP.md").read_text(encoding="utf-8")
        )
        self.assertEqual(map_problems, [])
        self.assertTrue(map_block.startswith("\n"))
        self.assertTrue(map_block.endswith("\n\n"))
        result = run_checker(self.root, "--sync")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        agents_block, _b2, _e2, problems = locate_block(
            (self.root / "AGENTS.md").read_text(encoding="utf-8")
        )
        self.assertEqual(problems, [])
        self.assertEqual(agents_block, map_block)

    def test_block_with_bom_on_first_line_is_accepted(self):
        self.write_agents_bytes(
            b"\xef\xbb\xbf" + BEGIN.encode("utf-8") + b"\n" + as_block(self.block).encode("utf-8") + END.encode("utf-8") + b"\n"
        )
        content, problems = extract_block((self.root / "AGENTS.md").read_text(encoding="utf-8"))
        self.assertEqual(problems, [])
        self.assertIn("MODULE-MAP.md#rotas-por-tarefa", content)

    def test_marker_in_prose_is_not_a_valid_pair(self):
        self.write_agents(f"# Instrucoes\n\ntexto {BEGIN} no meio da frase\n{END}\n")
        result = run_checker(self.root, "--quiet")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("linha isolada", (result.stdout + result.stderr).lower())

    def test_untracked_src_file_is_covered_and_physical_deletion_is_not(self):
        if not _git_available(self.root):
            self.skipTest("fixture sem git")
        _git(self.root, "init")
        _git(self.root, "add", "src/alpha.py")
        # arquivo novo NAO rastreado: precisa aparecer como orfao
        (self.root / "src" / "beta.py").write_text('"""Novo."""\n', encoding="utf-8")
        result = run_checker(self.root, "--quiet")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("beta.py", result.stdout + result.stderr)
        # citado no mapa, mas apagado do disco: nao pode virar EXTRA
        text = (self.root / "MODULE-MAP.md").read_text(encoding="utf-8")
        text = text.replace(
            "| `src/alpha.py` | 1 | Dono de alpha. |",
            "| `src/alpha.py` | 1 | Dono de alpha. |\n| `src/gama.py` | 1 | Removido. |",
        )
        (self.root / "MODULE-MAP.md").write_text(text, encoding="utf-8")
        _git(self.root, "add", "src/gama.py")
        (self.root / "src" / "gama.py").write_text('"""some."""\n', encoding="utf-8")
        _git(self.root, "add", "src/gama.py")
        (self.root / "src" / "gama.py").unlink()
        result = run_checker(self.root, "--quiet")
        self.assertNotIn("EXTRA", (result.stdout + result.stderr).upper())

    def test_duplicate_detection_only_counts_sections_a_to_f(self):
        text = self.map_text(self.block)
        # citacao legitima em anexo/prosa nao pode virar duplicata
        text += "\n## Anexo 1 — Camadas\n\n`src/alpha.py` reaparece so como prosa.\n"
        text = text.replace(
            "## Anexo 1 — Camadas",
            "## G. Scripts (informativa)\n\n| Arquivo | Responsabilidade |\n|---|---|\n"
            "| `src/alpha.py` | reaparece fora do escopo |\n\n## Anexo 1 — Camadas",
        )
        (self.root / "MODULE-MAP.md").write_text(text, encoding="utf-8")
        result = run_checker(self.root, "--quiet")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def _outside_repo(self, name: str):
        """Cria um diretorio IRMAO do repo fixture, com prefixo exclusivo.

        O proprio TemporaryDirectory cuida da limpeza (nada e apagado por nome
        fixo); o teste nunca toca em diretorio que nao criou.
        """
        temporary = tempfile.TemporaryDirectory(prefix=f"mapa-fora-{name}-")
        self.addCleanup(temporary.cleanup)
        outside = Path(temporary.name)
        (outside / "arquivo.py").write_text("X = 1\n", encoding="utf-8")
        return outside

    def test_route_escaping_the_repository_is_rejected_even_if_it_exists(self):
        outside = self._outside_repo("escape")
        relative = f"../{outside.name}/arquivo.py"
        escapes = (
            relative,
            "C:/Windows/win.ini",
            "\\Windows\\win.ini",
            "/etc/hosts",
        )
        for target in escapes:
            with self.subTest(target=target):
                self.write_map(self.block, route_target=target)
                result = run_checker(self.root, "--quiet")
                self.assertNotEqual(result.returncode, 0)
                text = (result.stdout + result.stderr).lower()
                self.assertTrue(
                    "fora do repositorio" in text or "proibido" in text,
                    result.stdout + result.stderr,
                )

    def test_sync_refuses_to_write_when_a_route_escapes_the_repository(self):
        outside = self._outside_repo("sync")
        self.write_map(self.block, route_target=f"../{outside.name}/arquivo.py")
        before = (self.root / "AGENTS.md").read_bytes()
        result = run_checker(self.root, "--sync")
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual((self.root / "AGENTS.md").read_bytes(), before)

    def test_sync_without_drift_stays_byte_identical(self):
        before = (self.root / "AGENTS.md").read_bytes()
        result = run_checker(self.root, "--sync")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual((self.root / "AGENTS.md").read_bytes(), before)


if __name__ == "__main__":
    unittest.main()
