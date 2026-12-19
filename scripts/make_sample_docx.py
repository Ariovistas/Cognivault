"""Regenerate sample_data/docs/software-engineering.docx (needs python-docx)."""

from pathlib import Path

import docx

OUT = Path(__file__).resolve().parent.parent / "sample_data" / "docs" / "software-engineering.docx"


def main() -> None:
    d = docx.Document()
    d.core_properties.title = "Software Engineering Practices"
    d.core_properties.author = "Cognivault sample data"
    d.add_heading("Software Engineering Practices", level=1)
    d.add_paragraph(
        "Version control is a system that records changes to files over time so you can see who changed what "
        "and return to earlier versions. Git is a distributed version control system: every clone holds the "
        "full history of the project."
    )
    d.add_paragraph(
        "A branch is an independent line of development. A pull request asks for the changes on one branch to "
        "be reviewed and merged into another branch, usually main."
    )
    d.add_heading("Testing", level=1)
    d.add_paragraph(
        "A unit test checks one small piece of code, such as a single function, in isolation. An integration "
        "test checks that several parts work together, for example an API endpoint and its database."
    )
    d.add_paragraph(
        "Test-driven development (TDD) is a practice in which you write a failing test first, then write just "
        "enough code to make it pass, and then refactor."
    )
    table = d.add_table(rows=1, cols=2)
    table.rows[0].cells[0].text = "Test type"
    table.rows[0].cells[1].text = "Typical speed"
    for name, speed in [("Unit", "milliseconds"), ("Integration", "seconds"), ("End-to-end", "minutes")]:
        row = table.add_row().cells
        row[0].text, row[1].text = name, speed
    d.add_heading("Continuous integration", level=1)
    d.add_paragraph(
        "Continuous integration (CI) is the practice of merging small changes often and running an automated "
        "build and the test suite on every change, so problems are found within minutes. Continuous delivery "
        "extends CI so that every change that passes the pipeline can be released at any time."
    )
    d.save(OUT)
    print("wrote", OUT)


if __name__ == "__main__":
    main()
