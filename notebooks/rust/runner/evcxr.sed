# Small changes to src/eval_context.rs of evcxr, applied while the image is built.

# The error of a `?` is printed as normal text. Mark it, so that the runner sees that the cell failed.
s/eprintln!("{}", error);/eprintln!("LAKEDOJO_ERROR\\n{}", error);/

# When a variable moved into the last expression, or that expression has a `?`, evcxr gave up on
# showing its value as a table or a chart.
/^ *CodeKind::WithFallback(fallback) => {/{
i\
                CodeKind::WithFallback(_) if error.code() == Some("E0382") => {}\
                CodeKind::WithFallback(_) if error.code() == Some("E0277") \&\& !state.allow_question_mark => {\
                    state.allow_question_mark = true;\
                    fixed_errors.insert("Allow question mark");\
                }
}
