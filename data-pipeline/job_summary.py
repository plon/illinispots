import os
from html import escape
from pathlib import Path


def write_summary(section: str, markdown: str) -> None:
    summary_dir = os.getenv("PIPELINE_SUMMARY_DIR")
    if summary_dir:
        # Workflows publish sections in reading order after all stages finish.
        directory = Path(summary_dir)
        directory.mkdir(parents=True, exist_ok=True)
        (directory / f"{section}.md").write_text(markdown, encoding="utf-8")
    elif summary_path := os.getenv("GITHUB_STEP_SUMMARY"):
        with open(summary_path, "a", encoding="utf-8") as summary:
            summary.write(markdown)


def markdown_table(headers, rows) -> str:
    def table_row(values):
        cells = [
            escape(" ".join(str(value).splitlines()))
            .replace("|", "&#124;")
            .replace("`", "&#96;")
            .replace("[", "&#91;")
            .replace("\\", "&#92;")
            for value in values
        ]
        return "| " + " | ".join(cells) + " |\n"

    return (
        table_row(headers)
        + table_row(["---"] * len(headers))
        + "".join(table_row(row) for row in rows)
    )


def write_building_exclusions(section, title, exclusions):
    markdown = f"\n### {title}\n\n"
    if not exclusions:
        write_summary(section, markdown + "No buildings excluded at this stage.\n")
        return

    impacts = []
    room_lists = []
    for name, reason, building in sorted(exclusions, key=lambda entry: entry[0]):
        rooms = building.get("rooms")
        sections = building.get("total_sections", "—")
        if isinstance(rooms, dict):
            room_count = len(rooms)
            room_lists.append((name, ", ".join(sorted(rooms)) or "—"))
        else:
            room_count = "—"
        impacts.append((name, reason, room_count, sections))

    markdown += f"**{len(impacts)} buildings excluded from this update.**\n\n"
    markdown += markdown_table(
        ("Building", "Reason", "Rooms affected", "Class sections affected"), impacts
    )
    if room_lists:
        markdown += "\n<details>\n<summary>Affected room numbers</summary>\n\n"
        markdown += markdown_table(("Building", "Rooms"), room_lists)
        markdown += "\n</details>\n"
    write_summary(section, markdown)
