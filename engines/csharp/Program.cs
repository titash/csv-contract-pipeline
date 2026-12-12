// Streaming CSV contract validator, a port of csv_contract/validator.py.
//
//     dotnet run -c Release -- CONTRACT.json INPUT.csv OUT_DIR
//
// Writes OUT_DIR/valid.csv and OUT_DIR/errors.csv with the same rows and
// messages as the Python engines, and prints a JSON summary.

using System.Text;
using System.Text.Json;
using System.Text.RegularExpressions;

if (args.Length != 3) { Console.Error.WriteLine("usage: CsvContract CONTRACT INPUT OUT_DIR"); return 2; }
using var doc = JsonDocument.Parse(File.ReadAllText(args[0]));
var root = doc.RootElement;
var f = root.GetProperty("file");
string Str(JsonElement o, string k, string d) =>
    o.TryGetProperty(k, out var v) && v.ValueKind == JsonValueKind.String ? v.GetString()! : d;

var enc = Str(f, "encoding", "utf-8").ToLowerInvariant().Replace('_', '-');
Encoding encoding;
try { encoding = enc is "utf-8" or "utf8" ? new UTF8Encoding(false, true) : Encoding.GetEncoding(enc); }
catch { Console.Error.WriteLine($"unsupported encoding {enc}"); return 2; }
var dialect = new Dialect(
    Str(f, "delimiter", ",")[0],
    f.TryGetProperty("text_qualifier", out var tq) && tq.ValueKind == JsonValueKind.String && tq.GetString()!.Length > 0 ? tq.GetString()![0] : '"',
    f.TryGetProperty("escape_char", out var ec) && ec.ValueKind == JsonValueKind.String ? ec.GetString()![0] : null,
    Str(f, "line_terminator", "\n"));
bool hasHeader = !f.TryGetProperty("has_header", out var hh) || hh.GetBoolean();
int skip = f.TryGetProperty("skip_rows", out var sr) ? sr.GetInt32() : 0;
var dsep = Str(f, "decimal_separator", ".");
var nulls = f.TryGetProperty("null_values", out var nv)
    ? nv.EnumerateArray().Select(v => v.GetString()!).ToHashSet() : new HashSet<string> { "" };

var cols = root.GetProperty("columns").EnumerateArray().Select(c => new Column(c)).ToArray();
var names = cols.Select(c => c.Name).ToArray();
int n = cols.Length;
var join = dialect.Delimiter == '|' ? " ; " : " | ";

using var reader = new CsvReader(new StreamReader(args[1], encoding, true, 1 << 20), dialect);
var outDir = args[2];
using var ok = new CsvWriter(Path.Combine(outDir, "valid.csv"), dialect);
using var bad = new CsvWriter(Path.Combine(outDir, "errors.csv"), dialect);

for (int i = 0; i < skip; i++) reader.Read();
if (hasHeader)
{
    var header = reader.Read() ?? new List<string>();
    if (!header.SequenceEqual(names))
    {
        Console.Error.WriteLine($"header [{string.Join(", ", header)}] does not match [{string.Join(", ", names)}]");
        return 3;
    }
}
ok.Write(names);
bad.Write(new[] { "line_number" }.Concat(names).Append("errors"));

var seen = cols.Select(_ => new Dictionary<string, long>()).ToArray();
long rows = 0, valid = 0, errCount = 0;
var errors = new List<string>();
List<string>? rec;
while ((rec = reader.Read()) != null)
{
    long line = reader.Line;
    rows++;
    errors.Clear();
    if (rec.Count != n) errors.Add($"expected {n} fields, got {rec.Count}");
    else
    {
        for (int i = 0; i < n; i++)
        {
            var e = cols[i].Check(rec[i], nulls, dsep);
            if (e != null) errors.Add(e);
        }
        if (errors.Count == 0)
            for (int i = 0; i < n; i++)
            {
                if (!cols[i].Unique) continue;
                if (seen[i].TryGetValue(rec[i], out var first))
                    errors.Add($"{cols[i].Name}: duplicate value '{rec[i]}' (first on line {first})");
                else seen[i][rec[i]] = line;
            }
    }
    if (errors.Count == 0) { ok.Write(rec); valid++; }
    else
    {
        bad.Write(new[] { line.ToString() }.Concat(rec).Append(string.Join(join, errors)));
        errCount++;
    }
}
Console.WriteLine($"{{\"rows\": {rows}, \"valid\": {valid}, \"errors\": {errCount}}}");
return 0;

record Dialect(char Delimiter, char Quote, char? Escape, string Eol);

sealed class Column
{
    public string Name, Kind, Format = "";
    public bool Nullable, Unique;
    int? length; int precision, scale;
    Regex? pattern; Regex? shape; char[] tokens = Array.Empty<char>();
    double? min, max; string minTxt = "", maxTxt = "";
    long lo, hi; bool isInt;
    // type "array": one cell holds several values
    Column? item; string itemSep = "|"; int? minItems, maxItems; bool uniqueItems;

    public Column(JsonElement c, bool nullableDefault = true)
    {
        Name = c.TryGetProperty("name", out var nm) ? nm.GetString()! : "";
        Kind = c.GetProperty("type").GetString()!;
        Nullable = c.TryGetProperty("nullable", out var nb) ? nb.GetBoolean() : nullableDefault;
        if (Kind == "array")
        {
            // items are required unless items.nullable says otherwise
            item = new Column(c.GetProperty("items"), false);
            if (c.TryGetProperty("item_separator", out var isp)) itemSep = isp.GetString()!;
            if (c.TryGetProperty("min_items", out var mi)) minItems = mi.GetInt32();
            if (c.TryGetProperty("max_items", out var ma)) maxItems = ma.GetInt32();
            uniqueItems = c.TryGetProperty("unique_items", out var ui) && ui.GetBoolean();
        }
        Unique = c.TryGetProperty("unique", out var u) && u.GetBoolean();
        if (c.TryGetProperty("length", out var l)) length = l.GetInt32();
        precision = c.TryGetProperty("precision", out var p) ? p.GetInt32() : 18;
        scale = c.TryGetProperty("scale", out var s) ? s.GetInt32() : 0;
        if (c.TryGetProperty("pattern", out var pt))
            pattern = new Regex("^(?:" + pt.GetString() + @")\z", RegexOptions.Compiled | RegexOptions.CultureInvariant);
        if (c.TryGetProperty("min", out var mn)) { min = mn.GetDouble(); minTxt = NumTxt(mn); }
        if (c.TryGetProperty("max", out var mx)) { max = mx.GetDouble(); maxTxt = NumTxt(mx); }
        (isInt, lo, hi) = Kind switch
        {
            "tinyint" => (true, 0L, 255L), "smallint" => (true, short.MinValue, short.MaxValue),
            "int" => (true, int.MinValue, int.MaxValue), "bigint" => (true, long.MinValue, long.MaxValue),
            _ => (false, 0L, 0L)
        };
        if (Kind is "date" or "datetime2")
        {
            Format = c.TryGetProperty("format", out var fm) ? fm.GetString()!
                : Kind == "date" ? "%Y-%m-%d" : "%Y-%m-%d %H:%M:%S";
            (shape, tokens) = DateShape(Format);
        }
    }

    // Python's f"{value}": 0 -> "0", 0.5 -> "0.5", 1.0 -> "1.0"
    static string NumTxt(JsonElement v) => v.GetRawText();

    static (Regex, char[]) DateShape(string fmt)
    {
        var sb = new StringBuilder("^");
        var toks = new List<char>();
        for (int i = 0; i < fmt.Length; i++)
        {
            if (fmt[i] == '%' && i + 1 < fmt.Length)
            {
                var t = fmt[++i];
                sb.Append(t switch
                {
                    'Y' => "([0-9]{4})", 'm' or 'd' or 'H' or 'M' or 'S' => "([0-9]{1,2})",
                    'f' => "([0-9]{1,6})", '%' => "%",
                    _ => throw new ArgumentException($"format token %{t} is not supported")
                });
                if (t != '%') toks.Add(t);
            }
            else sb.Append(Regex.Escape(fmt[i].ToString()));
        }
        sb.Append(@"\z");
        return (new Regex(sb.ToString(), RegexOptions.Compiled | RegexOptions.CultureInvariant), toks.ToArray());
    }

    bool ValidDate(string raw)
    {
        var m = shape!.Match(raw);
        if (!m.Success) return false;
        int y = 1900, mo = 1, d = 1, h = 0, mi = 0, s = 0;
        for (int i = 0; i < tokens.Length; i++)
        {
            int v = int.Parse(m.Groups[i + 1].ValueSpan);
            switch (tokens[i]) { case 'Y': y = v; break; case 'm': mo = v; break; case 'd': d = v; break;
                                 case 'H': h = v; break; case 'M': mi = v; break; case 'S': s = v; break; }
        }
        if (y < 1 || mo < 1 || mo > 12 || h > 23 || mi > 59 || s > 59 || d < 1) return false;
        return d <= DateTime.DaysInMonth(y, mo);
    }

    static bool AllDigits(ReadOnlySpan<char> s)
    {
        foreach (var ch in s) if (ch < '0' || ch > '9') return false;
        return true;
    }

    public string? Check(string raw, HashSet<string> nulls, string dsep, string? name = null)
    {
        var N = name ?? Name;
        if (nulls.Contains(raw)) return Nullable ? null : $"{N}: required";
        if (Kind == "array")
        {
            // count, then the first failing item, then repeated items
            var items = raw.Split(itemSep);
            int k = items.Length;
            if (minItems is int lo2 && k < lo2) return $"{N}: has {k} items, at least {lo2} required";
            if (maxItems is int hi2 && k > hi2) return $"{N}: has {k} items, at most {hi2} allowed";
            for (int i = 0; i < k; i++)
            {
                var e = item!.Check(items[i], nulls, dsep, $"{N}[{i + 1}]");
                if (e != null) return e;
            }
            if (uniqueItems)
            {
                var seenItems = new HashSet<string>(StringComparer.Ordinal);
                foreach (var it in items) if (!seenItems.Add(it)) return $"{N}: duplicate item '{it}'";
            }
            return null;
        }
        double? value = null;
        if (isInt)
        {
            var body = raw.AsSpan();
            if (body.Length > 0 && (body[0] == '+' || body[0] == '-')) body = body[1..];
            if (body.Length == 0 || !AllDigits(body)) return $"{N}: '{raw}' is not an {Kind}";
            var digits = body.TrimStart('0');
            if (digits.Length > 19 || !Int128.TryParse(raw, out var v) || v < lo || v > hi)
                return $"{N}: {raw} is outside the {Kind} range";
            value = (double)v;
        }
        else if (Kind == "decimal")
        {
            var text = dsep != "." ? raw.Replace(dsep, ".") : raw;
            var body = text.AsSpan();
            if (body.Length > 0 && (body[0] == '+' || body[0] == '-')) body = body[1..];
            int dot = body.IndexOf('.');
            var ip = dot < 0 ? body : body[..dot];
            var fp = dot < 0 ? ReadOnlySpan<char>.Empty : body[(dot + 1)..];
            bool ok = AllDigits(ip) && AllDigits(fp) && (ip.Length > 0 || (dot >= 0 && fp.Length > 0));
            if (!ok) return $"{N}: '{raw}' is not a decimal";
            var sig = (ip.ToString() + fp.ToString()).TrimStart('0');
            int sigLen = sig.Length == 0 ? 1 : sig.Length;
            if (fp.Length > scale || sigLen - fp.Length > precision - scale)
                return $"{N}: {raw} does not fit decimal({precision},{scale})";
            value = double.Parse(text, System.Globalization.CultureInfo.InvariantCulture);
        }
        else if (Kind == "bit")
        {
            if (raw != "0" && raw != "1") return $"{N}: '{raw}' is not a bit (0 or 1)";
            value = raw == "1" ? 1 : 0;
        }
        else if (Kind is "date" or "datetime2")
        {
            if (!ValidDate(raw)) return $"{N}: '{raw}' does not match {Format}";
        }
        else
        {
            if (Kind is "varchar" or "char")
                foreach (var ch in raw) if (ch > 127) return $"{N}: non-ASCII text in a {Kind} column";
            if (length is int L)
            {
                // Python counts code points, not UTF-16 units
                int count = 0;
                foreach (var ch in raw) if (!char.IsLowSurrogate(ch)) count++;
                if (count > L) return $"{N}: longer than {L} characters";
            }
            if (pattern != null && !pattern.IsMatch(raw)) return $"{N}: '{raw}' does not match the expected pattern";
        }
        if (value is double val && min is double mn && val < mn) return $"{N}: {raw} is below the minimum {minTxt}";
        if (value is double v2 && max is double mx && v2 > mx) return $"{N}: {raw} is above the maximum {maxTxt}";
        return null;
    }
}

/// Minimal streaming CSV reader with Python csv module semantics:
/// quotes open only at the start of a field, "" inside quotes is a quote
/// (or the escape char escapes), blank lines are skipped, and Line is
/// the physical line the record ends on (like reader.line_num).
sealed class CsvReader : IDisposable
{
    readonly TextReader r; readonly Dialect d;
    readonly char[] buf = new char[1 << 16]; int pos, len;
    readonly StringBuilder field = new();
    public long Line { get; private set; }
    long physical = 1;

    public CsvReader(TextReader r, Dialect d) { this.r = r; this.d = d; }

    int Next()
    {
        if (pos == len) { len = r.Read(buf, 0, buf.Length); pos = 0; if (len <= 0) { len = 0; return -1; } }
        return buf[pos++];
    }
    int Peek()
    {
        if (pos == len) { len = r.Read(buf, 0, buf.Length); pos = 0; if (len <= 0) { len = 0; return -1; } }
        return buf[pos];
    }

    public List<string>? Read()
    {
        while (true)
        {
            var row = new List<string>();
            field.Clear();
            bool inQuotes = false, any = false;
            int c;
            while (true)
            {
                c = Next();
                if (c == -1)
                {
                    if (!any && field.Length == 0) return null;
                    row.Add(field.ToString()); Line = physical; return row;
                }
                char ch = (char)c;
                if (inQuotes)
                {
                    if (d.Escape is char e && ch == e) { int n2 = Next(); if (n2 != -1) field.Append((char)n2); continue; }
                    if (ch == d.Quote)
                    {
                        if (d.Escape == null && Peek() == d.Quote) { Next(); field.Append(d.Quote); continue; }
                        inQuotes = false; continue;
                    }
                    if (ch == '\n') physical++;
                    field.Append(ch); continue;
                }
                if (d.Escape is char e2 && ch == e2) { int n2 = Next(); if (n2 != -1) field.Append((char)n2); any = true; continue; }
                if (ch == d.Quote && field.Length == 0) { inQuotes = true; any = true; continue; }
                if (ch == d.Delimiter) { row.Add(field.ToString()); field.Clear(); any = true; continue; }
                if (ch == '\r' || ch == '\n')
                {
                    if (ch == '\r' && Peek() == '\n') Next();
                    Line = physical; physical++;
                    if (!any && field.Length == 0) break;   // blank line: skip
                    row.Add(field.ToString()); return row;
                }
                field.Append(ch); any = true;
            }
        }
    }
    public void Dispose() => r.Dispose();
}

sealed class CsvWriter : IDisposable
{
    readonly StreamWriter w; readonly Dialect d; readonly string q, qq;
    public CsvWriter(string path, Dialect d)
    {
        this.d = d;
        w = new StreamWriter(path, false, new UTF8Encoding(false), 1 << 20);
        q = d.Quote.ToString();
        qq = d.Escape is char e ? e + q : q + q;
    }
    public void Write(IEnumerable<string> fields)
    {
        bool first = true;
        foreach (var v in fields)
        {
            if (!first) w.Write(d.Delimiter);
            first = false;
            if (v.IndexOfAny(new[] { d.Delimiter, d.Quote, '\r', '\n' }) >= 0)
                w.Write(q + v.Replace(q, qq) + q);
            else w.Write(v);
        }
        w.Write(d.Eol);
    }
    public void Dispose() => w.Dispose();
}
