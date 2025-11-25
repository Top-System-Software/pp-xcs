import re
from dataclasses import dataclass
from collections import defaultdict
from pathlib import Path
from typing import Optional, Tuple, List
import sys
from pathlib import Path


DRILL_RE = re.compile(
    r'^(?P<indent>\s*)CreateDrill\('
    r'"(?P<id>[^"]+)"\s*,\s*'
    r'"(?P<x>[^"]+)"\s*,\s*'
    r'"(?P<y>[^"]+)"\s*,\s*'
    r'"(?P<z>[^"]+)"\s*,\s*'
    r'(?P<dia>[^,]+)\s*,\s*'
    r'(?P<rest>.*)\);\s*$'
)


@dataclass
class Drill:
    line_idx: int
    indent: str
    id_full: str
    x: str
    y: str
    z: str
    dia: str
    rest: str
    idx: Optional[Tuple[int, int]]  # (ix, iy) extraído do "1;1"


@dataclass
class Pattern:
    orientation: str  # "vertical" (Y) ou "horizontal" (X)
    drills: List[Drill]
    qty_x: int
    qty_y: int
    dist_x: float
    dist_y: float


def _parse_idx(id_full: str) -> Optional[Tuple[int, int]]:
    # pega parte depois do "_" se existir
    if "_" in id_full:
        _, suffix = id_full.split("_", 1)
    else:
        suffix = id_full

    if ";" not in suffix:
        return None

    sx, sy = suffix.split(";", 1)
    try:
        return int(sx), int(sy)
    except ValueError:
        return None


def _fmt(val: float) -> str:
    # formata bonitinho: 128.0 -> "128", 46.5 -> "46.5"
    return f"{val:g}"


def detectar_padroes(drills: List[Drill]) -> List[Pattern]:
    # agrupar por possíveis padrões em Y (mesmo X)
    vert_groups = defaultdict(list)
    # agrupar por possíveis padrões em X (mesmo Y)
    horiz_groups = defaultdict(list)

    for d in drills:
        if d.idx is None:
            continue
        ix, iy = d.idx

        # chave: mesmo X, mesma config, mesmo "ix"
        vert_key = (d.x, d.z, d.dia.strip(), d.rest.strip(), ix)
        vert_groups[vert_key].append(d)

        # chave: mesmo Y, mesma config, mesmo "iy"
        horiz_key = (d.y, d.z, d.dia.strip(), d.rest.strip(), iy)
        horiz_groups[horiz_key].append(d)

    patterns: List[Pattern] = []
    used_lines = set()  # drills já usados em algum padrão

    # 1) padrões em Y (vertical)
    for group in vert_groups.values():
        if len(group) < 2:
            continue

        # ordenar por Y numérico
        try:
            group_sorted = sorted(group, key=lambda d: float(d.y))
        except ValueError:
            continue  # Y não numérico -> pula

        y_vals = [float(d.y) for d in group_sorted]
        steps = [y_vals[i+1] - y_vals[i] for i in range(len(y_vals)-1)]
        if not steps:
            continue

        # verifica se passo é constante
        first_step = steps[0]
        if first_step == 0:
            continue
        if any(abs(s - first_step) > 1e-4 for s in steps[1:]):
            continue

        # evita usar drills em mais de um padrão
        line_ids = {d.line_idx for d in group_sorted}
        if used_lines & line_ids:
            continue

        used_lines |= line_ids

        patterns.append(
            Pattern(
                orientation="vertical",
                drills=group_sorted,
                qty_x=1,
                qty_y=len(group_sorted),
                dist_x=0.0,
                dist_y=abs(first_step),
            )
        )

    # 2) padrões em X (horizontal), usando apenas drills ainda livres
    for group in horiz_groups.values():
        # filtra drills não usados
        group = [d for d in group if d.line_idx not in used_lines]
        if len(group) < 2:
            continue

        try:
            group_sorted = sorted(group, key=lambda d: float(d.x))
        except ValueError:
            continue

        x_vals = [float(d.x) for d in group_sorted]
        steps = [x_vals[i+1] - x_vals[i] for i in range(len(x_vals)-1)]
        if not steps:
            continue

        first_step = steps[0]
        if first_step == 0:
            continue
        if any(abs(s - first_step) > 1e-4 for s in steps[1:]):
            continue

        line_ids = {d.line_idx for d in group_sorted}
        if used_lines & line_ids:
            continue

        used_lines |= line_ids

        patterns.append(
            Pattern(
                orientation="horizontal",
                drills=group_sorted,
                qty_x=len(group_sorted),
                qty_y=1,
                dist_x=abs(first_step),
                dist_y=0.0,
            )
        )

    return patterns


def processar_arquivo(path_in: Path, path_out: Path) -> None:
    lines = path_in.read_text(encoding="utf-8").splitlines()

    drills: List[Drill] = []
    drills_by_line = {}

    # 1) parse de todos os CreateDrill
    for i, line in enumerate(lines):
        m = DRILL_RE.match(line)
        if not m:
            continue

        d = Drill(
            line_idx=i,
            indent=m.group("indent"),
            id_full=m.group("id"),
            x=m.group("x"),
            y=m.group("y"),
            z=m.group("z"),
            dia=m.group("dia"),
            rest=m.group("rest"),
            idx=_parse_idx(m.group("id")),
        )
        drills.append(d)
        drills_by_line[i] = d

    # 2) detectar padrões
    patterns = detectar_padroes(drills)

    # mapa: linha inicial -> pattern
    pattern_start_by_line = {}
    lines_to_remove = set()

    for p in patterns:
        # primeira furação do padrão (por ordem no arquivo)
        first_drill = min(p.drills, key=lambda d: d.line_idx)
        pattern_start_by_line[first_drill.line_idx] = p
        # as demais serão removidas
        for d in p.drills:
            if d.line_idx != first_drill.line_idx:
                lines_to_remove.add(d.line_idx)

    # 3) reconstruir o arquivo
    new_lines: List[str] = []

    for i, line in enumerate(lines):
        # se esta linha é a primeira de um padrão, insere CreatePattern antes
        if i in pattern_start_by_line:
            p = pattern_start_by_line[i]
            d0 = drills_by_line[i]

            if p.orientation == "vertical":
                # repetição em Y  -> várias linhas, 1 coluna
                rows = 1
                cols = p.qty_y
                row_dist = "0"
                col_dist = _fmt(p.dist_y)
                rot1, rot2 = 90, 90
            else:  # "horizontal"
                # repetição em X -> 1 linha, várias colunas
                rows = 1
                cols = p.qty_x
                row_dist = "0"
                col_dist = _fmt(p.dist_x)
                rot1, rot2 = 0, 90

            pattern_line = (
                f'{d0.indent}CreatePattern('
                f'{rows},{cols},'
                f'{row_dist},{col_dist},'
                f'{rot1},{rot2});'
            )
            reset_pattern = f'{d0.indent}ResetPattern();'

            new_lines.append(pattern_line)
            new_lines.append(line)          # primeiro CreateDrill
            new_lines.append(reset_pattern) # reseta o padrão
            continue

        # se é furo repetido de um padrão, pula
        if i in lines_to_remove:
            continue

        new_lines.append(line)

    path_out.write_text("\n".join(new_lines), encoding="utf-8")


if __name__ == "__main__":
    if len(sys.argv) < 2:
        print("Uso: CALL( arquivo-py ; CAMINHO_DA_PASTA )")
        sys.exit(1)

    pasta = Path(sys.argv[1])

    if not pasta.is_dir():
        print(f"Erro: '{pasta}' não é uma pasta.")
        sys.exit(1)

    # processa todos os .XCS da pasta (não recursivo)
    for entrada in pasta.glob("*.XCS"):
        saida = entrada.with_name(entrada.stem + ".XCS")
        processar_arquivo(entrada, saida)
        print("Gerado:", saida)

    # se quiser também pegar .xcs minúsculo:
    for entrada in pasta.glob("*.xcs"):
        saida = entrada.with_name(entrada.stem + ".XCS")
        processar_arquivo(entrada, saida)
        print("Gerado:", saida)
