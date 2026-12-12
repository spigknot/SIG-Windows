# -*- coding: utf-8 -*-
"""Vacina de economia de contexto: orcamento do prefixo e `.ignore`.

Cobre o REPO REAL (roda dentro de `release.py tests`) e mutacoes em fixture
git temporario (TemporaryDirectory exclusivo, nunca toca o indice real).
"""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import check_module_map as checker  # noqa: E402
import check_prompt_context as context  # noqa: E402


AGENTS = ROOT / "AGENTS.md"
MANIFEST = ROOT / "docs" / "agents" / "prompt-context.json"
IGNORE = ROOT / ".ignore"


class RealRepositoryBudgetTests(unittest.TestCase):
    def test_agents_fits_the_hard_byte_ceiling(self):
        size = AGENTS.stat().st_size
        self.assertLessEqual(size, checker.AGENTS_MAX_BYTES, f"AGENTS.md com {size} bytes")

    def test_the_ceiling_itself_is_the_agreed_number(self):
        """Trava o NUMERO acordado, nao o valor que a constante tiver na hora."""
        self.assertLessEqual(checker.AGENTS_MAX_BYTES, 5000)
        self.assertLessEqual(checker.STATIC_PREFIX_MAX_BYTES, 8000)
        self.assertLessEqual(checker.LARGE_FILE_BYTES, 200 * 1024)
        data = json.loads(MANIFEST.read_text(encoding="utf-8"))
        self.assertLessEqual(int(data["staticMaxBytes"]), 8000)

    def test_ignore_file_exists_at_repository_root(self):
        self.assertTrue(IGNORE.is_file(), ".ignore ausente na raiz")

    def test_every_large_text_file_is_ignored_or_allowlisted(self):
        problems = checker.check_large_files(ROOT)
        self.assertEqual(problems, [], "\n".join(problems))

    def test_no_dead_ignore_patterns(self):
        problems = checker.check_ignore_patterns(ROOT)
        self.assertEqual(problems, [], "\n".join(problems))

    def test_static_prefix_stays_within_its_own_ceiling(self):
        digests, total, _conditional = context.validate()
        data = json.loads(MANIFEST.read_text(encoding="utf-8"))
        self.assertLessEqual(total, int(data["staticMaxBytes"]))
        self.assertLessEqual(int(data["staticMaxBytes"]), checker.STATIC_PREFIX_MAX_BYTES)
        self.assertTrue(digests)


class FixtureBudgetTests(unittest.TestCase):
    """Fixture git temporario: nada do repo real e tocado."""

    def setUp(self):
        self._temporary = tempfile.TemporaryDirectory(prefix="economia-ctx-")
        self.addCleanup(self._temporary.cleanup)
        self.root = Path(self._temporary.name)
        self._git("init")
        self._git("config", "user.email", "teste@example.invalid")
        self._git("config", "user.name", "Teste")

    def _git(self, *args: str) -> subprocess.CompletedProcess:
        return subprocess.run(
            ["git", *args], cwd=str(self.root), capture_output=True, check=False
        )

    def _git(self, *args: str) -> subprocess.CompletedProcess:
        return subprocess.run(
            ["git", *args], cwd=str(self.root), capture_output=True, check=False
        )

    def write(self, relative: str, data=b"", *, size: int | None = None) -> Path:
        path = self.root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        if size is not None:
            path.write_bytes(b"x" * size)
        else:
            path.write_bytes(data if isinstance(data, bytes) else data.encode("utf-8"))
        return path

    def write_ignore(self, text: str) -> None:
        self.write(".ignore", text)

    def big_source(self, name: str = "src/monstro.py", size: int = 200 * 1024) -> Path:
        path = self.write(name, size=size)
        self._git("add", name)
        return path

    # ---- (a) AGENTS.md e prefixo estatico ------------------------------

    def test_agents_above_the_ceiling_fails(self):
        self.write("AGENTS.md", "x" * (checker.AGENTS_MAX_BYTES + 1))
        problems = checker.check_agents_size(self.root)
        self.assertTrue(problems, "AGENTS.md acima do teto passou")
        self.assertIn(str(checker.AGENTS_MAX_BYTES), problems[0])

    def test_agents_at_the_ceiling_passes(self):
        self.write("AGENTS.md", "x" * checker.AGENTS_MAX_BYTES)
        self.assertEqual(checker.check_agents_size(self.root), [])

    # ---- (b) .ignore ausente ------------------------------------------

    def test_missing_ignore_fails(self):
        problems = checker.check_ignore_present(self.root)
        self.assertEqual(len(problems), 1)
        self.assertIn(".ignore", problems[0])

    def test_present_ignore_passes(self):
        self.write_ignore("*.log\n")
        self.assertEqual(checker.check_ignore_present(self.root), [])

    # ---- (c) arquivos grandes -----------------------------------------

    def test_large_source_outside_allowlist_must_be_ignored(self):
        self.write_ignore("build/\n")
        self.big_source()
        problems = checker.check_large_files(self.root)
        self.assertTrue(problems, "fonte grande sem cobertura passou")
        self.assertIn("src/monstro.py", problems[0])

    def test_large_source_in_allowlist_passes(self):
        self.write_ignore("build/\n")
        self.big_source()
        original = checker.LARGE_FILE_ALLOWLIST
        checker.LARGE_FILE_ALLOWLIST = frozenset(set(original) | {"src/monstro.py"})
        self.addCleanup(setattr, checker, "LARGE_FILE_ALLOWLIST", original)
        self.assertEqual(checker.check_large_files(self.root), [])

    def test_large_file_covered_by_ignore_passes(self):
        self.iter_payload = self.big_source("dados/grande.json")
        self.write_ignore("dados/\n")
        self._git("add", ".ignore")
        self._git("add", "dados/grande.json")
        self.assertEqual(checker.check_large_files(self.root), [])

    def test_large_file_below_the_threshold_is_not_reported(self):
        self.write_ignore("build/\n")
        self.write("src/pequeno.py", size=checker.LARGE_FILE_BYTES - 1)
        self._git("add", "src/pequeno.py")
        self.assertEqual(checker.check_large_files(self.root), [])

    def test_nested_agents_md_must_be_covered(self):
        self.write_ignore("build/\n")
        self.write("docs/AGENTS.md", "x" * 10)
        self._git("add", "docs/AGENTS.md")
        problems = checker.check_large_files(self.root)
        self.assertTrue(problems, "AGENTS.md fora da raiz sem cobertura passou")
        self.assertIn("AGENTS.md", problems[0])

    def test_nested_agents_md_covered_by_ignore_passes(self):
        self.write("docs/AGENTS.md", "x" * 10)
        self.write_ignore("docs/\n")
        self._git("add", ".ignore")
        self._git("add", "docs/AGENTS.md")
        self.assertEqual(checker.check_large_files(self.root), [])

    def test_untracked_large_file_is_considered(self):
        self.write_ignore("build/\n")
        self.write("novo/grande.log", size=checker.LARGE_FILE_BYTES)
        problems = checker.check_large_files(self.root)
        self.assertTrue(problems, "arquivo nao rastreado ignorado pela vacina")

    # ---- politica de checkout limpo: universo == VERSIONAVEL -------------

    def test_versioned_and_untracked_are_both_considered(self):
        """Versionado grande reprova; artefato ignorado NUNCA entra no universo."""
        self.write_ignore("build/\n")
        self.write(".gitignore", "build/\ndist/\n*.pyc\n")
        self.write("dados/grande.json", size=checker.LARGE_FILE_BYTES)
        self._git("add", ".ignore")
        self._git("add", ".gitignore")
        self._git("add", "dados/grande.json")
        names = checker.budget_universe(self.root)
        self.assertIn("dados/grande.json", names)
        self.assertIn(".ignore", names)
        # artefatos de build, mesmo no disco, ficam fora (o .gitignore os exclui)
        (self.root / "dist").mkdir()
        (self.root / "dist" / "ffmpeg.exe").write_bytes(b"MZ" * 1024)
        (self.root / "build").mkdir()
        (self.root / "build" / "x.pyc").write_bytes(b"\x00" * 32)
        names = checker.budget_universe(self.root)
        self.assertNotIn("dist/ffmpeg.exe", names)
        self.assertNotIn("build/x.pyc", names)

    def test_pattern_live_only_inside_ignored_build_dir_is_dead(self):
        """Padrao que so casa em artefato de build morre no checkout limpo."""
        self.write(".gitignore", "build/\ndist/\n")
        (self.root / "build").mkdir()
        (self.root / "build" / "saida.pkg").write_bytes(b"x")
        self.write_ignore("build/\n*.pkg\n")
        self._git("add", ".gitignore")
        self._git("add", ".ignore")
        problems = checker.check_ignore_patterns(self.root)
        self.assertTrue(problems, "padrao vivo so em build/ passou como vivo")
        text = "\n".join(problems)
        self.assertIn("*.pkg", text)
        self.assertIn("build/", text)

    def test_deleted_versioned_file_leaves_the_universe(self):
        """Arquivo versionado que sumiu do disco nao pode virar ruido no gate."""
        self.write_ignore("build/\n")
        self.write("src/grande.py", size=checker.LARGE_FILE_BYTES)
        self._git("add", "src/grande.py")
        self._git("add", ".ignore")
        self.assertIn("src/grande.py", checker.budget_universe(self.root))
        (self.root / "src" / "grande.py").unlink()
        self.assertNotIn("src/grande.py", checker.budget_universe(self.root))

    # ---- (d) padrao morto ---------------------------------------------

    def test_dead_ignore_pattern_fails(self):
        self.write_ignore("nao-existe-em-lugar-nenhum/\n")
        self.big_source()
        problems = checker.check_ignore_patterns(self.root)
        self.assertTrue(problems, "padrao sem alvo passou")
        self.assertIn("nao-existe-em-lugar-nenhum", problems[0])

    def test_live_ignore_pattern_passes(self):
        self.big_source("build/artefato.py")
        self._git("add", "build/artefato.py")
        self.write_ignore("build/\n")
        self._git("add", ".ignore")
        self.assertEqual(checker.check_ignore_patterns(self.root), [])

    def test_comments_and_blank_lines_are_not_patterns(self):
        self.write_ignore("# comentario\n\n   \nbuild/\n")
        (self.root / "build").mkdir()
        (self.root / "build" / "a.txt").write_text("x", encoding="utf-8")
        self.assertEqual(checker.check_ignore_patterns(self.root), [])

    # ---- (e) basename sem barra casa em subdiretorio (imunidade) --------

    def test_basename_pattern_without_slash_matches_nested_file(self):
        """Regra basename (sem `/`) casa em qualquer profundidade.

        Semantica do Git: padrao sem barra ancora no basename, nao no topo.
        O checker delega ao `git check-ignore` sem pre-filtro por diretorio,
        entao `gerar.py` continua vivo cobrindo
        `docs/especialista/rodada1/gerar.py` (classe que deu falso alarme
        num checker com pre-filtro por primeiro componente).
        """
        self.write_ignore("gerar.py\n")
        self.write("docs/especialista/rodada1/gerar.py", '"""Guia."""\n')
        self._git("add", ".ignore")
        self._git("add", "docs/especialista/rodada1/gerar.py")
        self.assertEqual(checker.check_ignore_patterns(self.root), [])

    # ---- (f) .ignore filho com `!` reabrindo guia (falso verde) ---------

    def _require_rg(self):
        self.assertIsNotNone(shutil.which("rg"), "rg ausente: a busca real e exigida")

    def test_nested_ignore_negation_reopening_a_covered_guide_fails(self):
        """`!AGENTS.md` que efetivamente reabre o guia reprova citando o caminho.

        A cobertura usa so o `.ignore` da raiz (`core.excludesFile`) e nao
        enxerga a hierarquia que a busca respeita (filho vence o pai): dizer
        "coberto" aqui seria falso verde. Havendo `!` em filho, a decisao
        vem do `rg --files` em lote (fail-closed sem `rg`).
        """
        self._require_rg()
        self.write_ignore("nested/AGENTS.md\n")
        self.write("nested/.ignore", "!AGENTS.md\n")
        self.write("nested/AGENTS.md", "# guia\n")
        self._git("add", ".ignore")
        self._git("add", "nested/.ignore")
        self._git("add", "nested/AGENTS.md")
        problems = checker.check_nested_ignore_negations(self.root)
        self.assertTrue(problems, "reabertura por .ignore filho passou em silencio")
        self.assertIn("nested/AGENTS.md", "\n".join(problems))
        self.assertEqual(
            checker.check_large_files(self.root), [],
            "pre-condicao: a raiz sozinha diria 'coberto' (o falso verde)",
        )

    def test_nested_ignore_negation_of_unrelated_file_passes(self):
        """`!outro.txt` nao reabre o guia: PASS (sem o falso alarme do `!` amplo)."""
        self._require_rg()
        self.write_ignore("nested/AGENTS.md\n")
        self.write("nested/.ignore", "!outro.txt\n")
        self.write("nested/AGENTS.md", "# guia\n")
        self.write("nested/outro.txt", "irrelevante\n")
        self._git("add", ".ignore")
        self._git("add", "nested/.ignore")
        self._git("add", "nested/AGENTS.md")
        self._git("add", "nested/outro.txt")
        self.assertEqual(checker.check_nested_ignore_negations(self.root), [])

    def test_nested_ignore_negation_cancelled_by_later_pattern_passes(self):
        """`!AGENTS.md` seguido de `AGENTS.md` no mesmo filho: ainda oculto, PASS."""
        self._require_rg()
        self.write_ignore("nested/AGENTS.md\n")
        self.write("nested/.ignore", "!AGENTS.md\nAGENTS.md\n")
        self.write("nested/AGENTS.md", "# guia\n")
        self._git("add", ".ignore")
        self._git("add", "nested/.ignore")
        self._git("add", "nested/AGENTS.md")
        self.assertEqual(checker.check_nested_ignore_negations(self.root), [])

    def test_nested_ignore_without_negation_passes(self):
        """`.ignore` filho sem `!` so esconde mais: nao e falso verde."""
        self.write_ignore("build/\n")
        self.write("nested/.ignore", "*.log\n")
        self.assertEqual(checker.check_nested_ignore_negations(self.root), [])

    # ---- gate end-to-end: o `run()` precisa ARREPIAR cada regra ----------

    def _gate_raw(self):
        return subprocess.run(
            [sys.executable, str(ROOT / "scripts" / "check_module_map.py"),
             "--root", str(self.root), "--quiet"],
            cwd=str(ROOT), capture_output=True, text=True,
            encoding="utf-8", errors="replace", check=False,
        )

    def minimal_repo(self):
        """Esqueleto minimo aceito pelo `run()`: mapa com bloco, rotas e AGENTS espelho."""
        block = (
            "Mapa: [MODULE-MAP.md](MODULE-MAP.md#rotas-por-tarefa) — leia as ~40 "
            "linhas iniciais e abra o arquivo dono e a prova.\n"
            "Manutencao: `python scripts/check_module_map.py` e "
            "`python scripts/check_module_map.py --sync`.\n"
        )
        (self.root / "src").mkdir(exist_ok=True)
        (self.root / "src" / "alpha.py").write_text('"""Dono."""\n', encoding="utf-8")
        self._git("add", "src/alpha.py")
        (self.root / "MODULE-MAP.md").write_text(
            "# MODULE-MAP\n\n## Rotas por tarefa\n\n"
            "| id | pedido/sinonimos | primeiro arquivo | prova/teste ou guia |\n"
            "|---|---|---|---|\n"
            "| alpha | alpha | [src/alpha.py](src/alpha.py) | [src/alpha.py](src/alpha.py) |\n\n"
            "## A. Janela\n\n| Arquivo | Porte | Responsabilidade |\n|---|---:|---|\n"
            "| `src/alpha.py` | 1 | Dono. |\n\n"
            "## Manutencao\n\n"
            f"<!-- code-map:begin -->\n{block}<!-- code-map:end -->\n",
            encoding="utf-8",
        )
        (self.root / "AGENTS.md").write_text(
            f"# Instrucoes\n\n<!-- code-map:begin -->\n{block}<!-- code-map:end -->\n",
            encoding="utf-8",
        )

    def test_run_fails_when_agents_exceeds_the_ceiling(self):
        self.minimal_repo()
        self.write_ignore("build/\n")
        self._git("add", ".ignore")
        (self.root / "build").mkdir(exist_ok=True)
        (self.root / "build" / "a.log").write_text("x", encoding="utf-8")
        # Tudo o mais valido: o bloco/espelho continuam corretos e SO o teto
        # de bytes do AGENTS.md pode reprovar (prosa grande antes do bloco).
        agents = (self.root / "AGENTS.md").read_text(encoding="utf-8")
        padding = "Regra longa que so infla o arquivo.\n" * 200
        self.write("AGENTS.md", padding + agents)
        self.assertGreater((self.root / "AGENTS.md").stat().st_size, checker.AGENTS_MAX_BYTES)
        result = self._gate_raw()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("AGENTS.md com", result.stdout + result.stderr)

    def test_run_fails_when_ignore_is_missing(self):
        self.minimal_repo()
        result = self._gate_raw()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn(".ignore", result.stdout + result.stderr)

    def test_run_fails_when_a_large_file_is_uncovered(self):
        self.minimal_repo()
        self.write_ignore("build/\n")
        self._git("add", ".ignore")
        self.write("dados/grande.json", size=checker.LARGE_FILE_BYTES)
        self._git("add", "dados/grande.json")
        result = self._gate_raw()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("grande.json", result.stdout + result.stderr)

    def test_run_fails_when_a_pattern_is_dead(self):
        self.minimal_repo()
        self.write_ignore("nao-existe/\n")
        self._git("add", ".ignore")
        result = self._gate_raw()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("nao-existe", result.stdout + result.stderr)

    def test_run_fails_when_nested_ignore_reopens_a_covered_guide(self):
        """Gate ponta a ponta: `.ignore` filho com `!` efetivo reprova o `run()`."""
        self._require_rg()
        self.minimal_repo()
        self.write_ignore("build/\nnested/AGENTS.md\n")
        self._git("add", ".ignore")
        (self.root / "build").mkdir(exist_ok=True)
        (self.root / "build" / "a.log").write_text("x", encoding="utf-8")
        self.write("nested/AGENTS.md", "# guia aninhado\n")
        self.write("nested/.ignore", "!AGENTS.md\n")
        self._git("add", "nested/AGENTS.md")
        self._git("add", "nested/.ignore")
        result = self._gate_raw()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("nested/AGENTS.md", result.stdout + result.stderr)

    def test_run_passes_when_nested_negation_reopens_nothing(self):
        """Gate ponta a ponta: `!` de alvo irrelevante no filho nao reprova."""
        self._require_rg()
        self.minimal_repo()
        self.write_ignore("build/\nnested/AGENTS.md\n")
        self._git("add", ".ignore")
        (self.root / "build").mkdir(exist_ok=True)
        (self.root / "build" / "a.log").write_text("x", encoding="utf-8")
        self.write("nested/AGENTS.md", "# guia aninhado\n")
        self.write("nested/.ignore", "!outro.txt\n")
        self.write("nested/outro.txt", "irrelevante\n")
        self._git("add", "nested/AGENTS.md")
        self._git("add", "nested/.ignore")
        self._git("add", "nested/outro.txt")
        result = self._gate_raw()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_run_passes_when_every_budget_rule_is_met(self):
        self.minimal_repo()
        self.write_ignore("build/\n")
        self._git("add", ".ignore")
        (self.root / "build").mkdir(exist_ok=True)
        (self.root / "build" / "a.log").write_text("x", encoding="utf-8")
        result = self._gate_raw()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def _gate_raw(self):
        return subprocess.run(
            [sys.executable, str(ROOT / "scripts" / "check_module_map.py"),
             "--root", str(self.root), "--quiet"],
            cwd=str(ROOT), capture_output=True, text=True,
            encoding="utf-8", errors="replace", check=False,
        )


class CleanCheckoutTests(unittest.TestCase):
    """Checkout limpo: so arquivos versionaveis (+ os novos do trabalho).

    Nada de `dist/`, `build/`, `__pycache__`, `*.exe`/`*.zip`. O gate NAO pode
    exigir um build para passar: se exigisse, o CI reprovaria num clone novo.
    """

    def setUp(self):
        self._temporary = tempfile.TemporaryDirectory(prefix="checkout-limpo-")
        self.addCleanup(self._temporary.cleanup)
        self.root = Path(self._temporary.name)
        subprocess.run(["git", "init", "--quiet"], cwd=str(self.root), capture_output=True, check=False)
        subprocess.run(
            ["git", "config", "user.email", "teste@example.invalid"],
            cwd=str(self.root), capture_output=True, check=False,
        )
        subprocess.run(
            ["git", "config", "user.name", "Teste"],
            cwd=str(self.root), capture_output=True, check=False,
        )
        self.populate()

    def commit(self):
        subprocess.run(["git", "add", "-A"], cwd=str(self.root), capture_output=True, check=False)
        subprocess.run(
            ["git", "-c", "commit.gpgsign=false", "commit", "-qm", "limpo"],
            cwd=str(self.root), capture_output=True, check=False,
        )

    def populate(self):
        """Exatamente o que um clone traria: fontes, docs e o `.ignore`."""
        files = {
            ".gitignore": "build/\ndist/\n__pycache__/\n*.exe\n*.zip\n",
            ".ignore": "release/content_snapshot.json\n*.docx\n*.png\n",
            ".dist.sig-update.lock": "",
            "src/sig_app.py": '"""Monolito."""\n' + "+ pass\n" * 10,
            "src/alpha.py": '"""Dono."""\n',
            "tests/test_alpha.py": "def test_x():\n    pass\n",
            "scripts/check_module_map.py": '"""Gate."""\n',
            "assets/icon.png": b"\x89PNG\r\n\x1a\n",
            "modelos/modelo.docx": b"PK\x03\x04fake-docx",
            "release/content_snapshot.json": "{}",
            "release/latest.json": "{}",
        }
        for relative, content in files.items():
            path = self.root / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(content if isinstance(content, bytes) else content.encode("utf-8"))
        block = (
            "Mapa: [MODULE-MAP.md](MODULE-MAP.md#rotas-por-tarefa) — leia as ~40 "
            "linhas iniciais e abra o arquivo dono e a prova.\n"
            "Manutencao: `python scripts/check_module_map.py` e "
            "`python scripts/check_module_map.py --sync`.\n"
        )
        (self.root / "MODULE-MAP.md").write_text(
            "# MODULE-MAP\n\n## Rotas por tarefa\n\n"
            "| id | pedido/sinonimos | primeiro arquivo | prova/teste ou guia |\n"
            "|---|---|---|---|\n"
            "| alpha | alpha | [src/alpha.py](src/alpha.py) | [tests/test_alpha.py](tests/test_alpha.py) |\n\n"
            "## A. Janela\n\n| Arquivo | Porte | Responsabilidade |\n|---|---:|---|\n"
            "| `src/sig_app.py` | 1 | monolito |\n| `src/alpha.py` | 1 | Dono. |\n\n"
            "## Manutencao\n\n"
            f"<!-- code-map:begin -->\n{block}<!-- code-map:end -->\n",
            encoding="utf-8",
        )
        (self.root / "AGENTS.md").write_text(
            f"# Instrucoes\n\n<!-- code-map:begin -->\n{block}<!-- code-map:end -->\n",
            encoding="utf-8",
        )
        self.commit()

    def gate(self):
        return subprocess.run(
            [sys.executable, str(ROOT / "scripts" / "check_module_map.py"),
             "--root", str(self.root), "--quiet"],
            cwd=str(ROOT), capture_output=True, text=True,
            encoding="utf-8", errors="replace", check=False,
        )

    def test_no_build_artifact_exists_in_a_clean_checkout(self):
        names = {
            str(p.relative_to(self.root)).replace("\\", "/")
            for p in self.root.rglob("*") if p.is_file()
        }
        for forbidden in ("dist/", "build/", "__pycache__/", "node_modules/"):
            self.assertFalse(
                [n for n in names if n.startswith(forbidden) or f"/{forbidden}" in n],
                forbidden,
            )
        self.assertFalse([n for n in names if n.endswith((".exe", ".zip", ".pyc"))])

    def test_gate_passes_without_any_generated_directory(self):
        result = self.gate()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_gate_universe_ignores_artifacts_even_if_they_appear(self):
        """Um build local nao pode mudar o veredito: o universo e o versionavel."""
        before = len(checker.budget_universe(self.root))
        (self.root / "dist").mkdir()
        (self.root / "dist" / "ffmpeg.exe").write_bytes(b"MZ" * 1024)
        (self.root / "build").mkdir()
        (self.root / "build" / "cache.pyc").write_bytes(b"\x00" * 4096)
        (self.root / "__pycache__").mkdir()
        (self.root / "__pycache__" / "m.pyc").write_bytes(b"\x00" * 16)
        (self.root / "grande.log").write_text("x" * (checker.LARGE_FILE_BYTES + 1), encoding="utf-8")
        # Artefatos de build: o `.gitignore` os exclui, entao nao entram no universo.
        # O `grande.log` NAO e ignorado nem versionado: e trabalho novo e precisa
        # aparecer (unico item novo do universo, e o gate reprova por ele).
        self.assertEqual(len(checker.budget_universe(self.root)), before + 1)
        result = self.gate()
        self.assertNotEqual(result.returncode, 0)
        text = result.stdout + result.stderr
        self.assertIn("grande.log", text)
        for artifact in ("ffmpeg.exe", "cache.pyc", "m.pyc"):
            self.assertNotIn(artifact, text)

    def test_every_live_pattern_has_a_real_target_in_clean_checkout(self):
        self.assertEqual(checker.check_ignore_patterns(self.root), [])

    def test_new_work_file_still_counted(self):
        """Arquivo novo do trabalho (nao rastreado) continua entrando no universo."""
        path = self.root / "novo" / "grande.py"
        path.parent.mkdir(parents=True)
        path.write_text("# trabalho novo\n" + "# x\n" * 60000, encoding="utf-8")
        self.greater_than_large(path)
        result = self.gate()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("grande.py", result.stdout + result.stderr)

    def greater_than_large(self, path: Path):
        self.assertGreaterEqual(path.stat().st_size, checker.LARGE_FILE_BYTES)

    def test_clean_checkout_gate_is_fast(self):
        start = time.perf_counter()
        result = self.gate()
        elapsed = time.perf_counter() - start
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertLess(elapsed, 30.0, f"gate levou {elapsed:.1f}s num checkout limpo")


if __name__ == "__main__":
    unittest.main()
