//! Streaming CSV contract validator, a port of csv_contract/validator.py.
//!
//!     csv-contract CONTRACT.json INPUT.csv OUT_DIR
//!
//! Writes OUT_DIR/valid.csv and OUT_DIR/errors.csv with the same rows and
//! messages as the Python engines, and prints a JSON summary.

use regex::Regex;
use serde_json::Value;
use std::collections::HashMap;
use std::fs::File;
use std::io::{BufRead, BufReader, BufWriter};
use std::process::exit;

#[derive(Clone, Copy, PartialEq)]
enum Kind { Int(i128, i128), Decimal, Bit, Date, Text { ascii: bool }, Array }

struct Column {
    name: String,
    kind: Kind,
    kind_name: String,
    nullable: bool,
    unique: bool,
    length: Option<usize>,
    precision: u32,
    scale: u32,
    pattern: Option<Regex>,
    format: String,
    shape: Option<(Regex, Vec<char>)>,
    min: Option<f64>,
    max: Option<f64>,
    min_txt: String,
    max_txt: String,
    // type "array": one cell holds several values
    item: Option<Box<Column>>,
    item_sep: String,
    min_items: Option<usize>,
    max_items: Option<usize>,
    unique_items: bool,
}

fn num_txt(v: &Value) -> String {
    // Match Python's f"{value}": 0 -> "0", 0.5 -> "0.5", 1.0 -> "1.0"
    match v {
        Value::Number(n) if n.is_f64() => {
            let f = n.as_f64().unwrap();
            if f.fract() == 0.0 { format!("{:.1}", f) } else { format!("{}", f) }
        }
        other => other.to_string(),
    }
}

/// Regex for the text a strptime format accepts, plus the token order.
fn date_shape(fmt: &str) -> (Regex, Vec<char>) {
    let mut re = String::from("^");
    let mut toks = Vec::new();
    let chars: Vec<char> = fmt.chars().collect();
    let mut i = 0;
    while i < chars.len() {
        if chars[i] == '%' && i + 1 < chars.len() {
            let t = chars[i + 1];
            let part = match t {
                'Y' => "([0-9]{4})", 'm' | 'd' | 'H' | 'M' | 'S' => "([0-9]{1,2})",
                'f' => "([0-9]{1,6})", '%' => "%",
                _ => { eprintln!("format token %{} is not supported", t); exit(2) }
            };
            if t != '%' { toks.push(t); }
            re.push_str(part);
            i += 2;
        } else {
            re.push_str(&regex::escape(&chars[i].to_string()));
            i += 1;
        }
    }
    re.push('$');
    (Regex::new(&re).unwrap(), toks)
}

fn valid_date(raw: &str, shape: &(Regex, Vec<char>)) -> bool {
    let caps = match shape.0.captures(raw) { Some(c) => c, None => return false };
    let (mut y, mut mo, mut d, mut h, mut mi, mut s) = (1900i64, 1i64, 1i64, 0i64, 0i64, 0i64);
    for (i, t) in shape.1.iter().enumerate() {
        let v: i64 = caps[i + 1].parse().unwrap();
        match t { 'Y' => y = v, 'm' => mo = v, 'd' => d = v, 'H' => h = v,
                  'M' => mi = v, 'S' => s = v, _ => {} }
    }
    if y < 1 || !(1..=12).contains(&mo) || h > 23 || mi > 59 || s > 59 { return false; }
    let leap = (y % 4 == 0 && y % 100 != 0) || y % 400 == 0;
    let dim = [31, if leap { 29 } else { 28 }, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31];
    d >= 1 && d <= dim[(mo - 1) as usize]
}

fn is_int(raw: &str) -> bool {
    let b = raw.strip_prefix(['+', '-']).unwrap_or(raw);
    !b.is_empty() && b.bytes().all(|c| c.is_ascii_digit())
}

fn check(raw: &str, c: &Column, n: &str, nulls: &[String], dsep: &str) -> Option<String> {
    if nulls.iter().any(|v| v == raw) {
        return if c.nullable { None } else { Some(format!("{n}: required")) };
    }
    let mut value: Option<f64> = None;
    match c.kind {
        Kind::Array => {
            // count, then the first failing item, then repeated items
            let items: Vec<&str> = raw.split(c.item_sep.as_str()).collect();
            let k = items.len();
            if let Some(m) = c.min_items {
                if k < m { return Some(format!("{n}: has {k} items, at least {m} required")); }
            }
            if let Some(m) = c.max_items {
                if k > m { return Some(format!("{n}: has {k} items, at most {m} allowed")); }
            }
            let item = c.item.as_ref().unwrap();
            for (i, v) in items.iter().enumerate() {
                if let Some(e) = check(v, item, &format!("{n}[{}]", i + 1), nulls, dsep) {
                    return Some(e);
                }
            }
            if c.unique_items {
                let mut seen = std::collections::HashSet::new();
                for v in &items {
                    if !seen.insert(*v) { return Some(format!("{n}: duplicate item '{v}'")); }
                }
            }
            return None;
        }
        Kind::Int(lo, hi) => {
            if !is_int(raw) { return Some(format!("{n}: '{raw}' is not an {}", c.kind_name)); }
            let digits = raw.trim_start_matches(['+', '-']).trim_start_matches('0');
            let v: Option<i128> = if digits.len() > 19 { None } else { raw.parse().ok() };
            match v {
                Some(v) if v >= lo && v <= hi => value = Some(v as f64),
                _ => return Some(format!("{n}: {raw} is outside the {} range", c.kind_name)),
            }
        }
        Kind::Decimal => {
            let text = if dsep != "." { raw.replace(dsep, ".") } else { raw.to_string() };
            let body = text.strip_prefix(['+', '-']).unwrap_or(&text);
            let (ip, fp) = match body.split_once('.') { Some((a, b)) => (a, b), None => (body, "") };
            let digits = |s: &str| s.bytes().all(|b| b.is_ascii_digit());
            let ok = digits(ip) && digits(fp)
                && (!ip.is_empty() || (body.contains('.') && !fp.is_empty()));
            if !ok {
                return Some(format!("{n}: '{raw}' is not a decimal"));
            }
            let scale = fp.len() as i64;
            let sig = format!("{ip}{fp}");
            let sig = sig.trim_start_matches('0');
            let sig_len = if sig.is_empty() { 1 } else { sig.len() as i64 };
            if scale > c.scale as i64 || sig_len - scale > (c.precision - c.scale) as i64 {
                return Some(format!("{n}: {raw} does not fit decimal({},{})", c.precision, c.scale));
            }
            value = text.parse::<f64>().ok();
        }
        Kind::Bit => {
            if raw != "0" && raw != "1" { return Some(format!("{n}: '{raw}' is not a bit (0 or 1)")); }
            value = Some(if raw == "1" { 1.0 } else { 0.0 });
        }
        Kind::Date => {
            if !valid_date(raw, c.shape.as_ref().unwrap()) {
                return Some(format!("{n}: '{raw}' does not match {}", c.format));
            }
        }
        Kind::Text { ascii } => {
            if ascii && !raw.is_ascii() {
                return Some(format!("{n}: non-ASCII text in a {} column", c.kind_name));
            }
            if let Some(l) = c.length {
                if raw.chars().count() > l { return Some(format!("{n}: longer than {l} characters")); }
            }
            if let Some(p) = &c.pattern {
                if !p.is_match(raw) { return Some(format!("{n}: '{raw}' does not match the expected pattern")); }
            }
        }
    }
    if let (Some(v), Some(m)) = (value, c.min) {
        if v < m { return Some(format!("{n}: {raw} is below the minimum {}", c.min_txt)); }
    }
    if let (Some(v), Some(m)) = (value, c.max) {
        if v > m { return Some(format!("{n}: {raw} is above the maximum {}", c.max_txt)); }
    }
    None
}

fn parse_column(c: &Value, nullable_default: bool) -> Column {
    let kind_name = c["type"].as_str().unwrap().to_string();
    let kind = match kind_name.as_str() {
        "tinyint" => Kind::Int(0, 255),
        "smallint" => Kind::Int(-32768, 32767),
        "int" => Kind::Int(-2147483648, 2147483647),
        "bigint" => Kind::Int(i64::MIN as i128, i64::MAX as i128),
        "decimal" => Kind::Decimal, "bit" => Kind::Bit,
        "date" | "datetime2" => Kind::Date,
        "varchar" | "char" => Kind::Text { ascii: true },
        "nvarchar" | "nchar" => Kind::Text { ascii: false },
        "array" => Kind::Array,
        t => { eprintln!("unknown type {t}"); exit(2) }
    };
    let default_fmt = if kind_name == "date" { "%Y-%m-%d" } else { "%Y-%m-%d %H:%M:%S" };
    let format = c["format"].as_str().unwrap_or(default_fmt).to_string();
    Column {
        name: c["name"].as_str().unwrap_or("").to_string(),
        kind, nullable: c["nullable"].as_bool().unwrap_or(nullable_default),
        unique: c["unique"].as_bool().unwrap_or(false),
        length: c["length"].as_u64().map(|v| v as usize),
        precision: c["precision"].as_u64().unwrap_or(18) as u32,
        scale: c["scale"].as_u64().unwrap_or(0) as u32,
        pattern: c["pattern"].as_str().map(|p| Regex::new(&format!("^(?:{p})$")).expect("pattern")),
        shape: if kind == Kind::Date { Some(date_shape(&format)) } else { None },
        format, kind_name,
        min: c["min"].as_f64(), max: c["max"].as_f64(),
        min_txt: num_txt(&c["min"]), max_txt: num_txt(&c["max"]),
        // items are required unless items.nullable says otherwise
        item: if kind == Kind::Array { Some(Box::new(parse_column(&c["items"], false))) } else { None },
        item_sep: c["item_separator"].as_str().unwrap_or("|").to_string(),
        min_items: c["min_items"].as_u64().map(|v| v as usize),
        max_items: c["max_items"].as_u64().map(|v| v as usize),
        unique_items: c["unique_items"].as_bool().unwrap_or(false),
    }
}

fn main() {
    let args: Vec<String> = std::env::args().collect();
    if args.len() != 4 { eprintln!("usage: csv-contract CONTRACT INPUT OUT_DIR"); exit(2); }
    let contract: Value = serde_json::from_reader(File::open(&args[1]).expect("contract")).expect("json");
    let f = &contract["file"];
    let enc = f["encoding"].as_str().unwrap_or("utf-8").to_lowercase().replace('_', "-");
    if enc != "utf-8" && enc != "utf8" {
        eprintln!("only utf-8 input is supported by this engine (got {enc})"); exit(2);
    }
    let delim = f["delimiter"].as_str().unwrap_or(",").as_bytes()[0];
    let quote = f["text_qualifier"].as_str().unwrap_or("\"").as_bytes().first().copied().unwrap_or(b'"');
    let escape = f["escape_char"].as_str().map(|s| s.as_bytes()[0]);
    let has_header = f["has_header"].as_bool().unwrap_or(true);
    let skip = f["skip_rows"].as_u64().unwrap_or(0);
    let eol = f["line_terminator"].as_str().unwrap_or("\n");
    let dsep = f["decimal_separator"].as_str().unwrap_or(".").to_string();
    let nulls: Vec<String> = match f["null_values"].as_array() {
        Some(a) => a.iter().filter_map(|v| v.as_str().map(String::from)).collect(),
        None => vec![String::new()],
    };

    let cols: Vec<Column> = contract["columns"].as_array().expect("columns")
        .iter().map(|c| parse_column(c, true)).collect();
    let names: Vec<String> = cols.iter().map(|c| c.name.clone()).collect();
    let n = cols.len();
    let join = if delim == b'|' { " ; " } else { " | " };

    let mut rdr = csv::ReaderBuilder::new()
        .delimiter(delim).quote(quote).escape(escape).double_quote(escape.is_none())
        .has_headers(false).flexible(true)
        .from_reader(BufReader::with_capacity(1 << 20, File::open(&args[2]).expect("input")));
    let term = if eol == "\r\n" { csv::Terminator::CRLF } else { csv::Terminator::Any(b'\n') };
    let mk = |p: &str| csv::WriterBuilder::new().flexible(true).delimiter(delim).quote(quote)
        .double_quote(escape.is_none()).escape(escape.unwrap_or(b'\\')).terminator(term)
        .from_writer(BufWriter::with_capacity(1 << 20, File::create(p).expect("output")));
    let out = std::path::Path::new(&args[3]);
    let mut ok = mk(out.join("valid.csv").to_str().unwrap());
    let mut bad = mk(out.join("errors.csv").to_str().unwrap());

    let mut rec = csv::StringRecord::new();
    for _ in 0..skip { if !rdr.read_record(&mut rec).expect("read") { break; } }
    if has_header {
        rdr.read_record(&mut rec).expect("read");
        let header: Vec<&str> = rec.iter().collect();
        if header != names.iter().map(|s| s.as_str()).collect::<Vec<_>>() {
            eprintln!("header {:?} does not match {:?}", header, names); exit(3);
        }
    }
    ok.write_record(&names).unwrap();
    let mut hdr = vec!["line_number".to_string()];
    hdr.extend(names.iter().cloned());
    hdr.push("errors".into());
    bad.write_record(&hdr).unwrap();

    // The csv crate does not count skipped blank lines, so count physical
    // lines ourselves with a second sequential reader over the same file.
    let mut counter = LineCounter::new(&args[2]);

    let mut seen: Vec<HashMap<String, u64>> = cols.iter().map(|_| HashMap::new()).collect();
    let (mut rows, mut valid, mut errs_n) = (0u64, 0u64, 0u64);
    let mut errors: Vec<String> = Vec::new();
    while rdr.read_record(&mut rec).expect("read") {
        // Python's reader.line_num: the line the record ends on.
        let line = counter.end_line(rdr.position().byte());
        rows += 1;
        errors.clear();
        if rec.len() != n {
            errors.push(format!("expected {n} fields, got {}", rec.len()));
        } else {
            for (raw, c) in rec.iter().zip(cols.iter()) {
                if let Some(e) = check(raw, c, &c.name, &nulls, &dsep) { errors.push(e); }
            }
            if errors.is_empty() {
                for (i, c) in cols.iter().enumerate() {
                    if !c.unique { continue; }
                    let v = &rec[i];
                    match seen[i].get(v) {
                        Some(first) => errors.push(format!("{}: duplicate value '{v}' (first on line {first})", c.name)),
                        None => { seen[i].insert(v.to_string(), line); }
                    }
                }
            }
        }
        if errors.is_empty() {
            ok.write_record(&rec).unwrap();
            valid += 1;
        } else {
            let mut r = vec![line.to_string()];
            r.extend(rec.iter().map(String::from));
            r.push(errors.join(join));
            bad.write_record(&r).unwrap();
            errs_n += 1;
        }
    }
    ok.flush().unwrap();
    bad.flush().unwrap();
    println!("{{\"rows\": {rows}, \"valid\": {valid}, \"errors\": {errs_n}}}");
}

/// Counts '\n' bytes up to a byte offset, reading the file forward once.
struct LineCounter { r: BufReader<File>, at: u64, lines: u64, last: u8 }

impl LineCounter {
    fn new(path: &str) -> Self {
        LineCounter { r: BufReader::with_capacity(1 << 20, File::open(path).expect("input")), at: 0, lines: 1, last: 0 }
    }
    /// 1-based line number of the byte at `offset` (offsets only grow).
    fn line_at(&mut self, offset: u64) -> u64 {
        while self.at < offset {
            let buf = self.r.fill_buf().expect("read");
            if buf.is_empty() { break; }
            let take = std::cmp::min(buf.len() as u64, offset - self.at) as usize;
            self.lines += buf[..take].iter().filter(|&&b| b == b'\n').count() as u64;
            if take > 0 { self.last = buf[take - 1]; }
            self.at += take as u64;
            self.r.consume(take);
        }
        self.lines
    }
    /// Line of the last byte before `offset` (the end of a record).
    fn end_line(&mut self, offset: u64) -> u64 {
        let l = self.line_at(offset);
        if self.last == b'\n' { l - 1 } else { l }
    }
}
