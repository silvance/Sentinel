<#
TC-LOG-std: recompute Sentinel's recording-log chain (docs/12 section 4) WITHOUT Sentinel's code and WITHOUT
tools/sentinel_verify.py. PowerShell 7 + .NET only, plus a database reader.

    pwsh -NoProfile -File std_chain_check.ps1 -Database <copy of sentinel.db> [-AnchorsFrom "<drive>;<drive>"] [-Spool <folder>]
         [-Python <python.exe>]

THE EXAMINER'S PROCEDURE (what this script automates; every step can be done by hand):

 1. Work on a copy of sentinel.db (with its -wal file if there is one), behind a write blocker.
 2. Extract the chain with SQLite. With the sqlite3 command-line shell from sqlite.org:
        sqlite3 -readonly sentinel.db ".mode tabs" ".headers off" ".output chain.tsv" "SELECT seq, prev_hash, entry_hash, record FROM ledger_chain ORDER BY seq;"
        sqlite3 -readonly sentinel.db ".mode tabs" ".headers off" ".output segments.tsv" "SELECT segment_id, state, rel_path, sha256, size_bytes FROM segments ORDER BY segment_id;"
    (".output" writes the file directly as UTF-8; do not use a PowerShell '>' redirection, which can re-encode.)
    A record never holds a raw tab or line end (canonical JSON escapes them as \t and \n), so one line per entry.
    No sqlite3 shell is installed on the validation PC, so this script reads the same two queries with Python's
    sqlite3 module (the SQLite library; read-only, no Sentinel code), which is stated in its output.
 3. For entry n = 0, 1, 2, ...:
      * seq must be n (a gap or a wrong order is an alteration);
      * prev_hash must be 64 "0" for n = 0, else the entry_hash computed for n-1;
      * entry_hash = lowercase hex SHA-256 of the bytes  ASCII(prev_hash) followed by UTF-8(record).
        By hand: write those bytes to a file and run  Get-FileHash -Algorithm SHA256 <file>  (or
        certutil -hashfile <file> SHA256); compare with the stored entry_hash.
 4. Heads saved off the computer: each line of <drive>\Sentinel\<camera>\INDEX\chain_heads.log
    ("... seq=<n> hash=<64 hex> ... chain=<64 hex>"), recording_log_head in each review drive's
    Manifests\*\Export_Manifest.json, and the fingerprint written on a custody form. The hash computed for
    entry <n> must equal the saved hash. A saved seq beyond the last entry means entries were removed. A head
    whose chain= differs from the hash of entry 0 belongs to another log: it cannot confirm this one.
 5. The sealed recordings: for each segment in a sealed state (FINALIZED, INTERRUPTED, CORRUPT), the record of
    the latest entry with "table":"segments" and "key":"<segment_id>" holds data.sha256 and data.size_bytes;
    they must equal the row, and Get-FileHash of the file (spool\<rel_path>) must equal them.

WHAT THIS DOES NOT DO: the canonical-form check of each record, the kinds, the recorder's transition rules
(docs/12 section 7), the other eight covered tables, and the drive/other-log rules of section 9.4 beyond
"chain= differs". Those need a full implementation; see validation/results/independence/REPORT.md.
Output: one JSON object; exit 0 INTACT (chain level), 1 ALTERED, 2 NOT CONFIRMED.
#>
param(
    [Parameter(Mandatory = $true)][string]$Database,
    [string]$AnchorsFrom = "",   # drives, separated by ";"
    [string]$Spool = "",
    [string]$Python = "python"
)
$ErrorActionPreference = 'Stop'
$AnchorList = @($AnchorsFrom.Split(";") | Where-Object { $_ -ne "" })
$work = Join-Path ([IO.Path]::GetTempPath()) ("stdchain_" + [guid]::NewGuid().ToString("N"))
New-Item -ItemType Directory -Path $work | Out-Null
$chainTsv = Join-Path $work 'chain.tsv'
$segTsv = Join-Path $work 'segments.tsv'

# ---- step 2: extraction (read only). Python's sqlite3 module = the SQLite library; no Sentinel code.
$extract = @'
import sqlite3, sys
db, chain, segs = sys.argv[1:4]
c = sqlite3.connect("file:" + db.replace("\\", "/") + "?mode=ro", uri=True)
with open(chain, "w", encoding="utf-8", newline="\n") as f:
    for r in c.execute("SELECT seq, prev_hash, entry_hash, record FROM ledger_chain ORDER BY seq"):
        f.write("\t".join("" if v is None else str(v) for v in r) + "\n")
with open(segs, "w", encoding="utf-8", newline="\n") as f:
    for r in c.execute("SELECT segment_id, state, rel_path, sha256, size_bytes FROM segments ORDER BY segment_id"):
        f.write("\t".join("" if v is None else str(v) for v in r) + "\n")
c.close()
'@
$py = Join-Path $work 'extract.py'
[IO.File]::WriteAllText($py, $extract, [Text.UTF8Encoding]::new($false))
& $Python -I $py $Database $chainTsv $segTsv
if ($LASTEXITCODE -ne 0) { throw "extraction failed" }

$utf8 = [Text.UTF8Encoding]::new($false, $true)       # strict: invalid UTF-8 throws
$ascii = [Text.Encoding]::ASCII
$sha = [System.Security.Cryptography.SHA256]
function Hex([byte[]]$b) { return ([BitConverter]::ToString($b)).Replace('-', '').ToLowerInvariant() }

$findings = [System.Collections.Generic.List[object]]::new()
$notConfirmed = [System.Collections.Generic.List[object]]::new()
$computed = @{}
$prev = '0' * 64
$n = 0
$gfhAgree = 0; $gfhChecked = 0
$records = @{}
$lines = [IO.File]::ReadAllLines($chainTsv, $utf8)
foreach ($line in $lines) {
    if ($line -eq '') { continue }
    $parts = $line.Split("`t", 4)
    $seq = [long]$parts[0]; $prevHash = $parts[1]; $stored = $parts[2]; $record = $parts[3]
    if ($seq -ne $n) { $findings.Add(@{code = 'entry_missing_or_out_of_order'; position = $n; detail = "found seq $seq" }); break }
    if ($prevHash -ne $prev) { $findings.Add(@{code = 'link_broken'; position = [math]::Max($n - 1, 0) }); break }
    $bytes = [byte[]]($ascii.GetBytes($prevHash) + $utf8.GetBytes($record))
    $h = Hex ($sha::HashData($bytes))
    # the same bytes hashed through Get-FileHash, as an examiner would by hand
    $f = Join-Path $work ("e" + $n + ".bin")
    [IO.File]::WriteAllBytes($f, $bytes)
    $g = (Get-FileHash -LiteralPath $f -Algorithm SHA256).Hash.ToLowerInvariant()
    Remove-Item -LiteralPath $f
    $gfhChecked++; if ($g -eq $h) { $gfhAgree++ }
    if ($h -ne $stored) { $findings.Add(@{code = 'entry_altered'; position = $n }); break }
    $computed[$n] = $h
    $records[$n] = $record
    $prev = $h
    $n++
}
$entries = $n
$logName = if ($computed.ContainsKey(0)) { $computed[0] } else { $null }

# ---- step 4: heads saved off the computer
$heads = [System.Collections.Generic.List[object]]::new()
foreach ($d in $AnchorList) {
    $found = 0
    foreach ($log in (Get-ChildItem -Path (Join-Path $d 'Sentinel') -Filter 'chain_heads.log' -Recurse -ErrorAction SilentlyContinue)) {
        foreach ($l in [IO.File]::ReadAllLines($log.FullName)) {
            $m = [regex]::Match($l.Trim(), '^(\S+) seq=(\d+) hash=([0-9a-f]{64}) entry_utc=(\S*) reason=(\S+?)(?: chain=([0-9a-f]{64}))?$')
            if ($m.Success) { $heads.Add(@{drive = $d; source = 'chain_heads.log'; seq = [long]$m.Groups[2].Value; hash = $m.Groups[3].Value; chain = $(if ($m.Groups[6].Success) { $m.Groups[6].Value } else { $null }) }); $found++ }
        }
    }
    foreach ($mf in (Get-ChildItem -Path (Join-Path $d 'Manifests') -Filter 'Export_Manifest.json' -Recurse -ErrorAction SilentlyContinue)) {
        $j = Get-Content -LiteralPath $mf.FullName -Raw -Encoding utf8 | ConvertFrom-Json
        $rh = $j.recording_log_head
        if ($rh -and $rh.hash -match '^[0-9a-f]{64}$') { $heads.Add(@{drive = $d; source = 'Export_Manifest.json'; seq = [long]$rh.seq; hash = $rh.hash; chain = $rh.chain }); $found++ }
    }
    foreach ($cf in (Get-ChildItem -Path $d -Filter 'Chain_of_Custody_*.txt' -ErrorAction SilentlyContinue)) {
        $t = [IO.File]::ReadAllLines($cf.FullName)
        for ($i = 0; $i -lt $t.Count - 1; $i++) {
            $m = [regex]::Match($t[$i], '^\s*entry (\d+), written')
            if ($m.Success -and $t[$i + 1].Trim() -match '^[0-9a-f]{64}$') { $heads.Add(@{drive = $d; source = 'custody form'; seq = [long]$m.Groups[1].Value; hash = $t[$i + 1].Trim(); chain = $null }); $found++ }
        }
    }
    if ($found -eq 0) { $notConfirmed.Add(@{code = 'drive_has_no_head'; drive = $d }) }
}
$compared = @{}
foreach ($hd in $heads) {
    if ($hd.chain -and $logName -and $hd.chain -ne $logName) { $notConfirmed.Add(@{code = 'head_of_another_log'; drive = $hd.drive; seq = $hd.seq; source = $hd.source }); continue }
    $compared[$hd.drive] = 1
    if ($hd.seq -ge $entries) { $findings.Add(@{code = 'log_truncated'; position = $entries; head_seq = $hd.seq; source = $hd.source }) }
    elseif ($computed[[int]$hd.seq] -ne $hd.hash) { $findings.Add(@{code = 'head_mismatch'; position = $hd.seq; source = $hd.source }) }
}
foreach ($d in $AnchorList) { if (-not $compared.ContainsKey($d) -and -not ($notConfirmed | Where-Object { $_.drive -eq $d -and $_.code -eq 'drive_has_no_head' })) { $notConfirmed.Add(@{code = 'drive_not_compared'; drive = $d }) } }

# ---- step 5: sealed recordings against their latest entry (and the files)
$latest = @{}
foreach ($k in $records.Keys) {
    $r = $records[$k]
    if ($r.Contains('"table":"segments"')) {
        $o = $r | ConvertFrom-Json
        if ($o.table -eq 'segments' -and $o.data) { if (-not $latest.ContainsKey($o.key) -or $latest[$o.key].seq -lt $k) { $latest[$o.key] = @{seq = $k; data = $o.data } } }
    }
}
$segChecked = 0; $filesChecked = 0
foreach ($line in [IO.File]::ReadAllLines($segTsv, $utf8)) {
    if ($line -eq '') { continue }
    $p = $line.Split("`t")
    $id = $p[0]; $state = $p[1]; $rel = $p[2]; $shaRow = $p[3]; $size = $p[4]
    if ($state -notin @('FINALIZED', 'INTERRUPTED', 'CORRUPT')) { continue }
    $segChecked++
    if (-not $latest.ContainsKey($id)) { $findings.Add(@{code = 'segment_not_in_chain'; segment = $id; position = $entries }); continue }
    $e = $latest[$id]
    if ($e.data.sha256 -ne $shaRow -or [string]$e.data.size_bytes -ne $size -or $e.data.rel_path -ne $rel) { $findings.Add(@{code = 'segment_row_differs_from_chain'; segment = $id; position = $e.seq }) }
    if ($Spool -ne '') {
        $fp = Join-Path $Spool ($e.data.rel_path -replace '/', '\')
        if (Test-Path -LiteralPath $fp) {
            $filesChecked++
            $fh = (Get-FileHash -LiteralPath $fp -Algorithm SHA256).Hash.ToLowerInvariant()
            if ($fh -ne $e.data.sha256 -or (Get-Item -LiteralPath $fp).Length -ne [long]$e.data.size_bytes) { $findings.Add(@{code = 'file_differs_from_chain'; segment = $id; position = $e.seq }) }
        }
        else { $findings.Add(@{code = 'file_missing'; segment = $id; position = $e.seq }) }
    }
}
Remove-Item -LiteralPath $work -Recurse -Force
$verdict = if ($findings.Count) { 'ALTERED' } elseif ($notConfirmed.Count) { 'NOT CONFIRMED' } else { 'INTACT' }
$first = $findings | Sort-Object { if ($null -eq $_.position) { [long]::MaxValue } else { [long]$_.position } } | Select-Object -First 1
[ordered]@{
    tool               = 'std_chain_check.ps1 (PowerShell ' + $PSVersionTable.PSVersion.ToString() + ', .NET SHA256 + Get-FileHash)'
    reader             = 'Python sqlite3 module (SQLite library), read-only: no sqlite3 shell on this PC'
    verdict            = $verdict
    entries_confirmed  = $entries
    head               = $(if ($entries) { @{seq = $entries - 1; hash = $computed[[int]($entries - 1)] } } else { $null })
    log_name           = $logName
    getfilehash_agrees = "$gfhAgree of $gfhChecked"
    heads_found        = $heads.Count
    segments_checked   = $segChecked
    files_checked      = $filesChecked
    first_problem      = $first
    findings           = $findings
    not_confirmed      = $notConfirmed
} | ConvertTo-Json -Depth 6
exit $(if ($findings.Count) { 1 } elseif ($notConfirmed.Count) { 2 } else { 0 })
