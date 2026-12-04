#!/usr/bin/env python3
"""
Site Redesign Scraper — Preparador de contexto completo para redesign web.

Uso rápido:
    python scraper.py https://exemplo.pt
    python scraper.py   (modo interativo)
"""

from __future__ import annotations

import argparse
import asyncio
import sys
from pathlib import Path
from urllib.parse import urlparse

# Garante saída UTF-8 limpa no PowerShell / CMD do Windows
if hasattr(sys.stdout, "reconfigure"):
    try:
        sys.stdout.reconfigure(encoding="utf-8")
        sys.stderr.reconfigure(encoding="utf-8")
    except Exception:
        pass

try:
    from rich.console import Console
    from rich.panel import Panel
    from rich.prompt import Prompt
    from rich.table import Table

    from core.assets import download_site_images
    from core.crawler import crawl_school_site
    from core.reporter import generate_redesign_pack
    from core.utils import canonical_host, normalize_base_url, sanitize_filename
except ModuleNotFoundError as missing_err:
    req_file = Path(__file__).resolve().parent / "requirements.txt"
    print("\n[!] Faltam bibliotecas Python para rodar o scraper:", missing_err)
    print("\nInstale tudo rodando estes 2 comandos no terminal:")
    print(f'    pip install -r "{req_file}"')
    print("    python -m playwright install chromium\n")
    sys.exit(1)

console = Console()


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Extrai conteúdo, imagens, cores/fontes, prints e briefing completo."
    )
    parser.add_argument(
        "url",
        nargs="?",
        help="URL do site (ex: https://exemplo.pt). Se omitida, será perguntada no terminal.",
    )
    parser.add_argument(
        "-m",
        "--max-pages",
        type=int,
        default=25,
        help="Número máximo de páginas internas para coletar (padrão: 25).",
    )
    parser.add_argument(
        "--max-images",
        type=int,
        default=120,
        help="Limite máximo de imagens/logos baixados (padrão: 120).",
    )
    parser.add_argument(
        "-o",
        "--output",
        type=str,
        default="",
        help="Pasta de saída personalizada (padrão: ./output/<dominio>).",
    )
    parser.add_argument(
        "--delay",
        type=float,
        default=0.4,
        help="Intervalo em segundos entre cada página para não sobrecarregar o servidor (padrão: 0.4).",
    )
    parser.add_argument(
        "--mobile-all",
        action="store_true",
        help="Tira print Mobile de todas as páginas (por padrão, tira Mobile da Home e Desktop de todas).",
    )
    parser.add_argument(
        "--no-screenshots",
        action="store_true",
        help="Desativa a captura de prints de tela.",
    )
    parser.add_argument(
        "--no-images",
        action="store_true",
        help="Não faz download local das imagens/logos.",
    )
    parser.add_argument(
        "--no-raw-html",
        action="store_true",
        help="Não salva cópia do HTML bruto renderizado.",
    )
    return parser


async def run_pipeline(args: argparse.Namespace) -> int:
    console.print(
        Panel.fit(
            "[bold bright_cyan]Redesign Scraper[/bold bright_cyan]\n"
            "[dim]Coleta textos, estrutura, imagens, paleta visual, prints e auditoria SEO/UX[/dim]",
            border_style="bright_cyan",
        )
    )

    raw_url = args.url
    if not raw_url:
        raw_url = Prompt.ask(
            "[bold yellow]🌐 Digite a URL do site[/bold yellow] (ex: https://exemplo.pt)"
        )

    try:
        start_url = normalize_base_url(raw_url)
    except ValueError as err:
        console.print(f"[bold red]Erro:[/bold red] {err}")
        return 1

    domain_folder = sanitize_filename(canonical_host(urlparse(start_url).netloc))
    base_script_dir = Path(__file__).resolve().parent
    output_dir = (
        Path(args.output).resolve()
        if args.output
        else (base_script_dir / "output" / domain_folder)
    )
    output_dir.mkdir(parents=True, exist_ok=True)

    console.print(f"• [bold]Alvo:[/bold] [cyan]{start_url}[/cyan]")
    console.print(f"• [bold]Limite de páginas:[/bold] {args.max_pages}")
    console.print(f"• [bold]Pasta de saída:[/bold] [green]{output_dir}[/green]\n")

    # 1. Crawl + Renderização JS + Prints + Design Tokens
    try:
        pages, design_tokens, broken_links = await crawl_school_site(
            start_url=start_url,
            output_dir=output_dir,
            max_pages=max(1, args.max_pages),
            delay_seconds=max(0.0, args.delay),
            take_screenshots=not args.no_screenshots,
            mobile_all=args.mobile_all,
            save_raw_html=not args.no_raw_html,
        )
    except Exception as exc:
        err_msg = str(exc)
        if "Executable doesn't exist" in err_msg or "playwright install" in err_msg.lower():
            console.print(
                Panel(
                    "[bold red]O navegador Chromium do Playwright ainda não foi instalado![/bold red]\n\n"
                    "Rode este comando uma única vez no terminal e tente novamente:\n"
                    "[bold yellow]python -m playwright install chromium[/bold yellow]",
                    title="Falta instalar o navegador",
                    border_style="red",
                )
            )
            return 2
        console.print(f"[bold red]Falha durante a navegação:[/bold red] {exc}")
        return 1

    if not pages:
        console.print(
            "[bold red]Nenhuma página HTML pôde ser coletada.[/bold red] "
            "Verifique se o site está no ar e acessível publicamente."
        )
        return 1

    # 2. Download de logos e imagens
    url_to_local: dict[str, str] = {}
    assets_manifest = []
    if not args.no_images:
        url_to_local, assets_manifest = await download_site_images(
            pages=pages,
            output_dir=output_dir,
            max_images=max(1, args.max_images),
        )

    # 3. Geração de Markdown, JSONs e REDESIGN_BRIEF.md
    paths = generate_redesign_pack(
        start_url=start_url,
        output_dir=output_dir,
        pages=pages,
        design_tokens=design_tokens,
        broken_links=broken_links,
        url_to_local_asset=url_to_local,
        assets_manifest=assets_manifest,
    )

    total_docs = sum(len(p.documents) for p in pages)
    total_issues = sum(len(p.audit_issues) for p in pages) + len(broken_links)
    logos_count = sum(1 for a in assets_manifest if a.get("is_logo"))

    # Resumo final no terminal
    summary = Table(title="Resumo do Kit de Redesign Gerado", show_header=True, header_style="bold magenta")
    summary.add_column("Item Extraído", style="bold")
    summary.add_column("Quantidade / Caminho", style="cyan")

    summary.add_row("Páginas convertidas em Markdown", f"{len(pages)} págs → {output_dir / 'pages'}")
    summary.add_row("Logos + Imagens baixadas", f"{len(assets_manifest)} arquivos ({logos_count} logos) → {output_dir / 'assets'}")
    summary.add_row("Prints visuais (Desktop/Mobile)", "Desativado" if args.no_screenshots else str(output_dir / "screenshots"))
    summary.add_row("PDFs / Documentos catalogados", str(total_docs))
    summary.add_row("Pontos de melhoria detectados", f"{total_issues} oportunidades de UX/SEO/Acessibilidade")
    summary.add_row("Paleta de Cores e Fontes", str(paths["tokens"]))
    summary.add_row("Briefing Mestre de Redesign", f"[bold green]{paths['brief']}[/bold green]")

    console.print("\n")
    console.print(summary)

    console.print(
        Panel(
            "[bold green]✅ Tudo pronto para iniciar o redesign![/bold green]\n\n"
            "Abra o ficheiro de briefing e avance com o desenvolvimento:\n"
            f"[bold yellow]{paths['brief'].as_posix()}[/bold yellow]",
            border_style="green",
        )
    )
    return 0


def main() -> None:
    if sys.platform == "win32":
        asyncio.set_event_loop_policy(asyncio.WindowsProactorEventLoopPolicy())

    parser = build_parser()
    args = parser.parse_args()
    try:
        exit_code = asyncio.run(run_pipeline(args))
    except KeyboardInterrupt:
        console.print("\n[yellow]Execução interrompida pelo usuário.[/yellow]")
        exit_code = 130
    sys.exit(exit_code)


if __name__ == "__main__":
    main()
