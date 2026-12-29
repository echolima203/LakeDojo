//! What a Rust cell in a LakeDojo notebook can use: SQL results, tables and charts.
//!
//! ```ignore
//! let orders = lakedojo::result("orders")?;            // from the SQL cell named "orders"
//! let amounts = orders.column::<f64>("amount")?;       // Option<f64> when some are empty
//! lakedojo::Table::new().with("city", cities).with("total", totals)
//! ```

use std::fmt;
use std::fs::File;
use std::sync::Arc;

use arrow_array::cast::AsArray;
use arrow_array::types::{Date32Type, Float64Type, Int64Type, TimestampMicrosecondType};
use arrow_array::{
    Array, ArrayRef, BooleanArray, Date32Array, Float64Array, Int64Array, RecordBatch,
    StringArray, TimestampMicrosecondArray,
};
use arrow_cast::display::{ArrayFormatter, FormatOptions};
use arrow_cast::{CastOptions, cast_with_options};
use arrow_ipc::reader::StreamReader;
use arrow_schema::{DataType, TimeUnit};
use chrono::{DateTime, NaiveDate, NaiveDateTime};
use plotters::prelude::*;
use serde_json::{Value, json};

const MAX_ROWS: usize = 1000;
const MAX_COLUMNS: usize = 200;
const MAX_CELL: usize = 5000;

#[derive(Debug, Clone)]
pub struct Error(String);

impl fmt::Display for Error {
    fn fmt(&self, out: &mut fmt::Formatter<'_>) -> fmt::Result {
        out.write_str(&self.0)
    }
}

impl std::error::Error for Error {}

fn error(problem: impl fmt::Display) -> Error {
    Error(problem.to_string())
}

/// The result of the SQL cell with this name, as it was when that cell last ran.
pub fn result(name: &str) -> Result<Table, Error> {
    let missing = || {
        Error(format!("There is no SQL result called {name}. Run the SQL cell with that name again."))
    };
    if name.is_empty() || !name.chars().all(|c| c.is_alphanumeric() || c == '_') {
        return Err(missing());
    }
    let place = std::env::var("LAKEDOJO_RESULTS").map_err(|_| missing())?;
    let file = File::open(format!("{place}-{name}.arrow")).map_err(|_| missing())?;
    let reader = StreamReader::try_new_buffered(file, None).map_err(error)?;
    let schema = reader.schema();
    let batches = reader.collect::<Result<Vec<_>, _>>().map_err(error)?;
    let all = arrow_select::concat::concat_batches(&schema, &batches).map_err(error)?;
    let names = schema.fields().iter().map(|field| field.name().clone()).collect();
    Ok(Table { names, columns: all.columns().to_vec() })
}

/// A table with named columns. When it is the last expression of a cell, it is shown.
#[derive(Clone, Default)]
pub struct Table {
    names: Vec<String>,
    columns: Vec<ArrayRef>,
}

impl Table {
    pub fn new() -> Table {
        Table::default()
    }

    /// Adds a column. Every column has the same number of rows.
    ///
    /// # Panics
    /// When the number of rows is different.
    pub fn with<T: Item>(mut self, name: &str, values: impl IntoIterator<Item = T>) -> Table {
        let column = T::write(values.into_iter().collect());
        if !self.columns.is_empty() {
            let (rows, new) = (self.rows(), column.len());
            assert_eq!(rows, new, "The table has {rows} rows, but the column {name} has {new}");
        }
        self.names.push(name.to_owned());
        self.columns.push(column);
        self
    }

    pub fn rows(&self) -> usize {
        self.columns.first().map_or(0, |column| column.len())
    }

    pub fn names(&self) -> &[String] {
        &self.names
    }

    /// The values of a column. T can be f64, i64, bool, String, NaiveDate or NaiveDateTime,
    /// or an Option of these when the column can have empty values.
    pub fn column<T: Item>(&self, name: &str) -> Result<Vec<T>, Error> {
        let at = self.names.iter().position(|other| other == name).ok_or_else(|| {
            Error(format!("There is no column called {name}. There are: {}", self.names.join(", ")))
        })?;
        T::read(&self.columns[at]).map_err(|problem| Error(format!("Column {name}: {problem}")))
    }

    /// The table as one RecordBatch, for the arrow crates.
    pub fn to_arrow(&self) -> Result<RecordBatch, Error> {
        let columns = self.names.iter().zip(&self.columns).map(|(name, column)| (name, column.clone(), true));
        RecordBatch::try_from_iter_with_nullable(columns).map_err(error)
    }

    fn to_json(&self) -> Value {
        let options = FormatOptions::new().with_display_error(true);
        let rows = self.rows().min(MAX_ROWS);
        let shown = &self.columns[..self.columns.len().min(MAX_COLUMNS)];
        let texts: Vec<_> = shown.iter().map(|c| ArrayFormatter::try_new(c, &options)).collect();
        let cell = |column: usize, row: usize| {
            if shown[column].is_null(row) {
                return Value::Null;
            }
            let Ok(text) = &texts[column] else { return json!("?") };
            let mut text = text.value(row).to_string();
            if text.chars().count() > MAX_CELL {
                text = text.chars().take(MAX_CELL).chain(['…']).collect();
            }
            json!(text)
        };
        let columns = shown.iter().zip(&self.names).map(|(column, name)| {
            let kind = column.data_type();
            let kind = match kind {
                _ if kind.is_numeric() => "number".to_owned(),
                DataType::Utf8 | DataType::LargeUtf8 | DataType::Utf8View => "text".to_owned(),
                DataType::Boolean => "true or false".to_owned(),
                DataType::Date32 => "date".to_owned(),
                DataType::Timestamp(..) => "date and time".to_owned(),
                _ => kind.to_string(),
            };
            json!({"name": name, "type": kind})
        });
        let columns: Vec<_> = columns.collect();
        let rows: Vec<Vec<_>> = (0..rows).map(|row| (0..shown.len()).map(|c| cell(c, row)).collect()).collect();
        json!({
            "columns": columns, "rows": rows,
            "row_count": self.rows(), "column_count": self.columns.len(),
        })
    }

    #[doc(hidden)]
    pub fn evcxr_display(&self) {
        display("application/vnd.lakedojo.table+json", &self.to_json().to_string());
    }
}

/// A chart, drawn with the plotters crate.
#[derive(Debug)]
pub struct Chart(String);

/// Draws a chart of this width and height. `draw` gets a white area to draw on.
///
/// ```ignore
/// use plotters::prelude::*;
/// lakedojo::chart(640, 400, |area| {
///     let mut chart = ChartBuilder::on(area).margin(10).x_label_area_size(30).y_label_area_size(40)
///         .build_cartesian_2d(0..10, 0..100)?;
///     chart.configure_mesh().draw()?;
///     chart.draw_series(LineSeries::new((0..10).map(|x| (x, x * x)), &BLUE))?;
///     Ok(())
/// })
/// ```
///
/// # Panics
/// When `draw` fails.
pub fn chart(
    width: u32,
    height: u32,
    draw: impl FnOnce(&Area) -> Result<(), Box<dyn std::error::Error>>,
) -> Chart {
    let mut svg = String::new();
    let done = {
        // The area must be gone before the text can be used.
        let area = SVGBackend::with_string(&mut svg, (width, height)).into_drawing_area();
        area.fill(&WHITE).map_err(Into::into).and_then(|()| draw(&area)).and_then(|()| Ok(area.present()?))
    };
    if let Err(problem) = done {
        panic!("The chart could not be drawn: {problem}");
    }
    Chart(svg)
}

/// What `chart` draws on.
pub type Area<'a> = DrawingArea<SVGBackend<'a>, plotters::coord::Shift>;

impl Chart {
    #[doc(hidden)]
    pub fn evcxr_display(&self) {
        display("image/svg+xml", &self.0);
    }
}

fn display(kind: &str, content: &str) {
    println!("EVCXR_BEGIN_CONTENT {kind}\n{content}\nEVCXR_END_CONTENT");
}

/// A value that a column can hold.
pub trait Item: Sized {
    #[doc(hidden)]
    fn read(column: &ArrayRef) -> Result<Vec<Self>, Error>;
    #[doc(hidden)]
    fn write(values: Vec<Self>) -> ArrayRef;
}

/// For each type: what it is in Arrow, how to get it out, and how to put it in.
macro_rules! items {
    ($($type:ty, $kind:expr, $read:expr, $write:expr;)*) => {$(
        impl Item for Option<$type> {
            fn read(column: &ArrayRef) -> Result<Vec<Self>, Error> {
                let strict = CastOptions { safe: false, ..Default::default() };
                let column = cast_with_options(column, &$kind, &strict).map_err(error)?;
                #[allow(clippy::redundant_closure_call)]
                Ok(($read)(&column))
            }
            fn write(values: Vec<Self>) -> ArrayRef {
                #[allow(clippy::redundant_closure_call)]
                ($write)(values)
            }
        }
        impl Item for $type {
            fn read(column: &ArrayRef) -> Result<Vec<Self>, Error> {
                let empty = || Error(format!("some values are empty. Use Option<{}>", stringify!($type)));
                <Option<$type>>::read(column)?.into_iter().map(|v| v.ok_or_else(empty)).collect()
            }
            fn write(values: Vec<Self>) -> ArrayRef {
                <Option<$type>>::write(values.into_iter().map(Some).collect())
            }
        }
    )*};
}

const MOMENT: DataType = DataType::Timestamp(TimeUnit::Microsecond, None);
/// Arrow counts the days from 1970, and chrono from the year 1.
const DAYS_TO_1970: i32 = 719_163;

items! {
    f64, DataType::Float64,
        |c: &ArrayRef| c.as_primitive::<Float64Type>().iter().collect(),
        |v| Arc::new(Float64Array::from(v)) as ArrayRef;
    i64, DataType::Int64,
        |c: &ArrayRef| c.as_primitive::<Int64Type>().iter().collect(),
        |v| Arc::new(Int64Array::from(v)) as ArrayRef;
    bool, DataType::Boolean,
        |c: &ArrayRef| c.as_boolean().iter().collect(),
        |v| Arc::new(BooleanArray::from(v)) as ArrayRef;
    String, DataType::Utf8,
        |c: &ArrayRef| c.as_string::<i32>().iter().map(|v| v.map(str::to_owned)).collect(),
        |v| Arc::new(StringArray::from(v)) as ArrayRef;
    NaiveDate, DataType::Date32,
        |c: &ArrayRef| c.as_primitive::<Date32Type>().iter()
            .map(|v| v.and_then(|days| NaiveDate::from_num_days_from_ce_opt(days + DAYS_TO_1970))).collect(),
        |v: Vec<Option<NaiveDate>>| Arc::new(Date32Array::from_iter(v.into_iter()
            .map(|v| v.map(|day| chrono::Datelike::num_days_from_ce(&day) - DAYS_TO_1970)))) as ArrayRef;
    NaiveDateTime, MOMENT,
        |c: &ArrayRef| c.as_primitive::<TimestampMicrosecondType>().iter()
            .map(|v| v.and_then(DateTime::from_timestamp_micros).map(|v| v.naive_utc())).collect(),
        |v: Vec<Option<NaiveDateTime>>| Arc::new(TimestampMicrosecondArray::from_iter(v.into_iter()
            .map(|v| v.map(|v| v.and_utc().timestamp_micros())))) as ArrayRef;
}

/// So that the values of other common types can go in a column without a conversion.
macro_rules! also {
    ($($type:ty => $as:ty;)*) => {$(
        impl Item for $type {
            fn read(column: &ArrayRef) -> Result<Vec<Self>, Error> {
                let problem = |v| Error(format!("{v} is too large for {}", stringify!($type)));
                <$as>::read(column)?.into_iter().map(|v| <$type>::try_from(v).map_err(|_| problem(v))).collect()
            }
            fn write(values: Vec<Self>) -> ArrayRef {
                <$as>::write(values.into_iter().map(|v| v as $as).collect())
            }
        }
    )*};
}

also! {
    i32 => i64;
    u32 => i64;
    usize => i64;
}

impl Item for &str {
    fn read(_: &ArrayRef) -> Result<Vec<Self>, Error> {
        Err(Error("use String instead of &str".into()))
    }
    fn write(values: Vec<Self>) -> ArrayRef {
        Arc::new(StringArray::from(values))
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn values_come_back() {
        let day = NaiveDate::from_ymd_opt(2026, 12, 28).unwrap();
        let table = Table::new()
            .with("day", [day])
            .with("moment", [day.and_hms_opt(10, 30, 0)])
            .with("amount", [Some(1.5)])
            .with("n", [3usize])
            .with("city", ["Metz"]);
        assert_eq!(table.column::<NaiveDate>("day").unwrap(), [day]);
        assert_eq!(table.column::<NaiveDateTime>("moment").unwrap(), [day.and_hms_opt(10, 30, 0).unwrap()]);
        assert_eq!(table.column::<f64>("n").unwrap(), [3.0]);
        assert_eq!(table.column::<String>("city").unwrap(), ["Metz"]);
        assert_eq!(table.to_json()["rows"][0], json!(["2026-12-28", "2026-12-28T10:30:00", "1.5", "3", "Metz"]));
        assert!(table.column::<f64>("city").is_err());
    }

    #[test]
    fn empty_values_need_an_option() {
        let table = Table::new().with("x", [Some(1), None].map(|v| v.map(i64::from)));
        assert!(table.column::<i64>("x").unwrap_err().to_string().contains("Option<i64>"));
        assert_eq!(table.column::<Option<i64>>("x").unwrap(), [Some(1), None]);
        assert_eq!(table.to_json()["rows"][1][0], Value::Null);
    }

    #[test]
    fn chart_is_svg() {
        let chart = chart(200, 100, |area| {
            let mut chart = ChartBuilder::on(area).build_cartesian_2d(0..10, 0..100)?;
            chart.draw_series(LineSeries::new((0..10).map(|x| (x, x * x)), &BLUE))?;
            Ok(())
        });
        assert!(chart.0.contains("<polyline"));
    }
}
