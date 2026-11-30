# Markdown section from `govulncheck -mode=binary -format json`: jq -rs -f govulncheck-comment.jq govulncheck.json
# The first trace frame of a finding tells how deep it is in the binary: a function, only a package, or only a module.
def rank: {symbol: 0, package: 1, module: 2}[.];
def icon: {symbol: "🟥", package: "🟨", module: "⬜"}[.];
def lbl: {symbol: "symbol linked", package: "package linked, symbol not", module: "module only, code not linked"}[.];
def level: if .trace[0].function != null then "symbol" elif .trace[0].package != null then "package" else "module" end;

(map(select(.osv).osv) | map({key: .id, value: .}) | from_entries) as $osv
| (map(select(.config).config) | first // {}) as $cfg
| [.[] | select(.finding).finding]
| group_by(.osv)
| map(
    . as $f
    | ($f | map(level) | sort_by(rank) | first) as $lvl
    | ($osv[$f[0].osv] // {}) as $o
    | {
        id: $f[0].osv,
        cve: (($o.aliases // []) | map(select(startswith("CVE-"))) | first // ""),
        module: $f[0].trace[0].module,
        version: ($f[0].trace[0].version // ""),
        fixed: ($f | map(.fixed_version // empty) | first // ""),
        level: $lvl,
        funcs: ($f | map(select(level == "symbol") | .trace[0].function) | unique | .[:3]),
        summary: ($o.summary // "")
      }
  )
| sort_by([(.level | rank), .id]) as $rows
| "<details><summary>govulncheck (Go binary): \($rows | length) \(if ($rows | length) == 1 then "vulnerability" else "vulnerabilities" end), \($rows | map(select(.level == "symbol")) | length) with the vulnerable symbol linked in</summary>",
  "",
  (if ($rows | length) == 0 then "No known vulnerabilities in the Go modules or standard library of the binary." else
    ("| | Vulnerability | Module | Installed | Fixed in | Linked in the binary |", "|---|---|---|---|---|---|"),
    ($rows[:25][]
      | "| \(.level | icon) | [\(.id)](https://pkg.go.dev/vuln/\(.id))\(if .cve != "" then " (\(.cve))" else "" end) | `\(.module)` | `\(.version)` | \(if .fixed == "" then "–" else "`\(.fixed)`" end) | \(.level | lbl)\(if (.funcs | length) > 0 then ": " + (.funcs | map("`\(.)`") | join(", ")) else "" end) |"),
    (if ($rows | length) > 25 then "", "…and \($rows | length - 25) more." else empty end)
  end),
  "",
  "<sub>Informational. A linked symbol is in the binary, not necessarily called; the govulncheck source scan workflow gives call traces. Database \($cfg.db_last_modified // "unknown").</sub>",
  "",
  "</details>",
  ""
