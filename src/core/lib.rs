use pyo3::prelude::*;

#[cfg(unix)]
mod sandbox_posix;

const DEFAULT_OUTPUT_LIMIT_BYTES: usize = 10 * 1024 * 1024;

/// Executes a child process under hardware resource limits on POSIX platforms.
#[pyfunction]
#[pyo3(signature = (command, args, input_data, time_limit_ms, memory_limit_mb, output_limit_bytes = None))]
fn execute_native(
    py: Python<'_>,
    command: String,
    args: Vec<String>,
    input_data: String,
    time_limit_ms: u64,
    memory_limit_mb: u64,
    output_limit_bytes: Option<usize>,
) -> PyResult<PyObject> {
    #[cfg(unix)]
    {
        let out_limit = output_limit_bytes.unwrap_or(DEFAULT_OUTPUT_LIMIT_BYTES);
        let result = py.allow_threads(|| {
            sandbox_posix::execute_posix(
                &command,
                &args,
                &input_data,
                time_limit_ms,
                memory_limit_mb,
                out_limit,
            )
        });

        let dict = pyo3::types::PyDict::new(py);
        dict.set_item("status", result.status)?;
        dict.set_item("exit_code", result.exit_code)?;
        dict.set_item("cpu_time_ms", result.cpu_time_ms)?;
        dict.set_item("peak_memory_bytes", result.peak_memory_bytes)?;
        dict.set_item("stdout", result.stdout)?;
        dict.set_item("stderr", result.stderr)?;
        dict.set_item("error_message", result.error_message)?;

        Ok(dict.into())
    }
    #[cfg(not(unix))]
    {
        let _ = (
            py,
            command,
            args,
            input_data,
            time_limit_ms,
            memory_limit_mb,
            output_limit_bytes,
        );
        Err(pyo3::exceptions::PyOSError::new_err(
            "POSIX execution sandbox is only supported on Linux/Unix systems.",
        ))
    }
}

/// Aestra native sandboxing core module.
#[pymodule]
fn aestra_core(_py: Python<'_>, m: &PyModule) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(execute_native, m)?)?;
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::DEFAULT_OUTPUT_LIMIT_BYTES;

    #[test]
    fn default_output_limit_matches_python_config() {
        assert_eq!(DEFAULT_OUTPUT_LIMIT_BYTES, 10 * 1024 * 1024);
    }

    #[cfg(unix)]
    #[test]
    fn posix_large_stdin_does_not_deadlock() {
        let payload = "x".repeat(128 * 1024);
        let res = super::sandbox_posix::execute_posix(
            "/bin/cat",
            &[],
            &payload,
            2000,
            256,
            DEFAULT_OUTPUT_LIMIT_BYTES,
        );
        assert_eq!(res.status, "OK");
        assert_eq!(res.stdout.len(), payload.len());
    }
}
