# Markdown section from `govulncheck -mode=binary -format json` (a stream of objects; read it with jq -s). Informational only.
# jq -rs -f govulncheck-comment.jq govulncheck.json
# A finding's first trace frame says how deep the vulnerability is in the binary: a function (the vulnerable symbol is linked in),
# only a package (imported, symbol not linked) or only a module (in the build list, code not linked).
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
  "<sub>Informational, not a gate. Binary mode shows a symbol is in the binary, not that it is called; the govulncheck source scan workflow (manual dispatch) gives call traces. Database \($cfg.db_last_modified // "unknown").</sub>",
  "",
  "</details>",
  ""
