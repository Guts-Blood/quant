"""Check fresher annual CFO/profit signs against the original PDFs shared with the margin study."""

import argparse
import hashlib
import re
import subprocess
from pathlib import Path

import duckdb
import pandas as pd

from .broad02_originals import cached, paired_values
from .broad03_deep_actions import BASE, frozen

SECTIONS = {
    "NETCASH_OPERATE": ("合并现金流量表", ("母公司现金流量表", "合并所有者权益变动表")),
    "NETPROFIT": ("合并利润表", ("母公司利润表", "合并现金流量表")),
}


def section(lines, name, stops):
    for i, line in enumerate(lines):
        heading = re.sub(r"\s+", "", line)
        if not re.fullmatch(r"[0-9一二三四五六七八九、.．（）()]*" + name, heading):
            continue
        for j in range(i + 1, min(i + 450, len(lines))):
            if re.fullmatch(
                r"[0-9一二三四五六七八九、.．（）()]*(?:" + "|".join(stops) + ")",
                re.sub(r"\s+", "", lines[j]),
            ):
                yield lines[i:j]
                break


def check(lines, field, current, prior):
    for block in section(lines, *SECTIONS[field]):
        for i, line in enumerate(block):
            compact = re.sub(r"\s+", "", line)
            if field == "NETPROFIT":
                if not re.match(
                    r"^(?:[一二三四五六七八九]+[、.．])?净利润[（(]", compact
                ):
                    continue
            else:
                if not compact.startswith("经营活动产生的现金流"):
                    continue
                if "净额" not in re.sub(r"\s+", "", "".join(block[i : i + 3])):
                    continue
            if paired_values(block[i : i + 2], [compact], current, prior):
                return True
    return False


def main(cache):
    p = frozen()
    originals = pd.read_csv(
        "research/broad-pilots/02-originals.csv", dtype={"code": str}
    ).rename(columns={"original": "original_pdf"})
    with duckdb.connect() as con:
        financial = (
            con.execute(
                "select * from read_parquet(?)", [str(BASE.parent / "annual.parquet")]
            )
            .df()
            .set_index(["code", "fiscal"])
        )
    todo = pd.concat(
        [
            p[["year", arm, "decision"]].rename(columns={arm: "code"}).assign(old=arm)
            for arm in ("persistent", "one_year")
        ]
    )
    todo["year"] -= 1
    todo = todo.merge(
        originals[["code", "year", "display", "art", "original_pdf", "sha256"]],
        on=["code", "year"],
    ).drop_duplicates(["code", "year"])
    rows = []
    cache.mkdir(exist_ok=True, parents=True)
    for r in todo.itertuples():
        row = {
            "code": r.code,
            "year": r.year,
            "arm_from_old_filing": r.old,
            "original_pdf": r.original_pdf,
            "published": r.display,
            "sha256": r.sha256,
            "new_state": None,
        }
        if pd.isna(r.sha256) or pd.Timestamp(str(r.display)[:10]) >= r.decision:
            row["status"] = "original_not_available"
            rows.append(row)
            continue
        pdf = cached(r.original_pdf, cache / f"{r.art}.pdf")
        if hashlib.sha256(pdf.read_bytes()).hexdigest() != r.sha256:
            raise ValueError(f"Changed filing: {r.art}")
        txt = cache / f"{r.art}.txt"
        if not txt.exists():
            subprocess.run(["pdftotext", "-layout", pdf, txt], check=True)
        lines = txt.read_text(errors="replace").splitlines()
        good = True
        for field in SECTIONS:
            current = financial.loc[(r.code, r.year), field]
            prior = financial.loc[(r.code, r.year - 1), field]
            ok = check(lines, field, current, prior)
            row[field + "_verified"] = ok
            if ok:
                row[field] = current
                row[field + "_prior"] = prior
            else:
                good = False
        row["status"] = (
            "two_periods_verified" if good else "amounts_or_layout_unresolved"
        )
        if good:
            row["new_state"] = (
                "nonpositive"
                if row["NETCASH_OPERATE"] <= row["NETPROFIT"]
                else "persistent"
                if row["NETCASH_OPERATE_prior"] > row["NETPROFIT_prior"]
                else "one_year"
            )
        rows.append(row)
    x = pd.DataFrame(rows)
    x.to_csv("research/broad-pilots/03-deep-filing-audit.csv", index=False)
    print(x.status.value_counts().to_string())
    print(pd.crosstab(x.arm_from_old_filing, x.new_state).to_string())


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--cache", type=Path, default=BASE / "filings")
    main(p.parse_args().cache)
