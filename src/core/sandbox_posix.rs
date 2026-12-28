#![cfg(unix)]

use std::ffi::CString;

#[derive(Debug)]
pub struct RawExecutionResult {
    pub status: String,
    pub exit_code: i32,
    pub cpu_time_ms: f64,
    pub peak_memory_bytes: u64,
    pub stdout: String,
    pub stderr: String,
    pub error_message: Option<String>,
}

fn close_fd(fd: &mut libc::c_int) {
    if *fd >= 0 {
        unsafe {
            libc::close(*fd);
        }
        *fd = -1;
    }
}

fn kill_process_group(pid: libc::pid_t) {
    unsafe {
        if libc::kill(-pid, libc::SIGKILL) != 0 {
            libc::kill(pid, libc::SIGKILL);
        }
    }
}

fn error_result(message: &str) -> RawExecutionResult {
    RawExecutionResult {
        status: "INTERNAL_ERROR".to_string(),
        exit_code: 1,
        cpu_time_ms: 0.0,
        peak_memory_bytes: 0,
        stdout: String::new(),
        stderr: String::new(),
        error_message: Some(message.to_string()),
    }
}

pub fn execute_posix(
    command: &str,
    args: &[String],
    input_data: &str,
    time_limit_ms: u64,
    memory_limit_mb: u64,
    output_limit_bytes: usize,
) -> RawExecutionResult {
    unsafe {
        let mut stdin_pipe: [libc::c_int; 2] = [-1, -1];
        let mut stdout_pipe: [libc::c_int; 2] = [-1, -1];
        let mut stderr_pipe: [libc::c_int; 2] = [-1, -1];

        if libc::pipe(stdin_pipe.as_mut_ptr()) < 0
            || libc::pipe(stdout_pipe.as_mut_ptr()) < 0
            || libc::pipe(stderr_pipe.as_mut_ptr()) < 0
        {
            close_fd(&mut stdin_pipe[0]);
            close_fd(&mut stdin_pipe[1]);
            close_fd(&mut stdout_pipe[0]);
            close_fd(&mut stdout_pipe[1]);
            close_fd(&mut stderr_pipe[0]);
            close_fd(&mut stderr_pipe[1]);
            return error_result("Failed to create POSIX IPC pipes");
        }

        let pid = libc::fork();

        if pid < 0 {
            close_fd(&mut stdin_pipe[0]);
            close_fd(&mut stdin_pipe[1]);
            close_fd(&mut stdout_pipe[0]);
            close_fd(&mut stdout_pipe[1]);
            close_fd(&mut stderr_pipe[0]);
            close_fd(&mut stderr_pipe[1]);
            return error_result("POSIX fork() call failed");
        }

        if pid == 0 {
            // Isolate child into its own process group for clean tree termination.
            let _ = libc::setpgid(0, 0);

            let cpu_seconds = (time_limit_ms / 1000) + 1;
            let rlim_cpu = libc::rlimit {
                rlim_cur: cpu_seconds as libc::rlim_t,
                rlim_max: (cpu_seconds + 1) as libc::rlim_t,
            };
            libc::setrlimit(libc::RLIMIT_CPU, &rlim_cpu);

            let memory_bytes = memory_limit_mb * 1024 * 1024;
            let rlim_mem = libc::rlimit {
                rlim_cur: memory_bytes as libc::rlim_t,
                rlim_max: memory_bytes as libc::rlim_t,
            };
            libc::setrlimit(libc::RLIMIT_AS, &rlim_mem);

            libc::dup2(stdin_pipe[0], libc::STDIN_FILENO);
            libc::dup2(stdout_pipe[1], libc::STDOUT_FILENO);
            libc::dup2(stderr_pipe[1], libc::STDERR_FILENO);

            libc::close(stdin_pipe[0]);
            libc::close(stdin_pipe[1]);
            libc::close(stdout_pipe[0]);
            libc::close(stdout_pipe[1]);
            libc::close(stderr_pipe[0]);
            libc::close(stderr_pipe[1]);

            let c_cmd = match CString::new(command) {
                Ok(c) => c,
                Err(_) => libc::_exit(1),
            };

            let mut c_args: Vec<CString> = Vec::with_capacity(args.len() + 1);
            c_args.push(c_cmd.clone());
            for arg in args {
                if let Ok(c) = CString::new(arg.as_str()) {
                    c_args.push(c);
                }
            }

            let mut c_args_ptrs: Vec<*const libc::c_char> =
                c_args.iter().map(|c| c.as_ptr()).collect();
            c_args_ptrs.push(std::ptr::null());

            let env_ptrs: [*const libc::c_char; 1] = [std::ptr::null()];
            libc::execve(c_cmd.as_ptr(), c_args_ptrs.as_ptr(), env_ptrs.as_ptr());
            libc::_exit(127);
        }

        close_fd(&mut stdin_pipe[0]);
        close_fd(&mut stdout_pipe[1]);
        close_fd(&mut stderr_pipe[1]);

        let mut in_fd = stdin_pipe[1];
        let mut out_fd = stdout_pipe[0];
        let mut err_fd = stderr_pipe[0];

        let input_bytes = input_data.as_bytes();
        let mut in_offset: usize = 0;

        if input_bytes.is_empty() {
            close_fd(&mut in_fd);
        } else {
            let flags = libc::fcntl(in_fd, libc::F_GETFL, 0);
            if flags >= 0 {
                let _ = libc::fcntl(in_fd, libc::F_SETFL, flags | libc::O_NONBLOCK);
            }
        }

        let mut stdout_buf = Vec::new();
        let mut stderr_buf = Vec::new();
        let mut buf = [0u8; 4096];

        let wall_clock_limit = std::time::Duration::from_millis((time_limit_ms * 2).max(2000));
        let start_time = std::time::Instant::now();
        let mut timed_out = false;
        let mut output_exceeded = false;

        while out_fd >= 0 || err_fd >= 0 || in_fd >= 0 {
            if start_time.elapsed() > wall_clock_limit {
                timed_out = true;
                kill_process_group(pid);
                break;
            }

            let mut fds: [libc::pollfd; 3] = [
                libc::pollfd {
                    fd: out_fd,
                    events: if out_fd >= 0 { libc::POLLIN } else { 0 },
                    revents: 0,
                },
                libc::pollfd {
                    fd: err_fd,
                    events: if err_fd >= 0 { libc::POLLIN } else { 0 },
                    revents: 0,
                },
                libc::pollfd {
                    fd: in_fd,
                    events: if in_fd >= 0 { libc::POLLOUT } else { 0 },
                    revents: 0,
                },
            ];

            let poll_res = libc::poll(fds.as_mut_ptr(), 3, 50);
            if poll_res < 0 {
                let err = std::io::Error::last_os_error();
                if err.raw_os_error() == Some(libc::EINTR) {
                    continue;
                }
                break;
            }

            if in_fd >= 0 && (fds[2].revents & (libc::POLLOUT | libc::POLLERR | libc::POLLHUP)) != 0
            {
                if (fds[2].revents & (libc::POLLERR | libc::POLLHUP)) != 0 {
                    close_fd(&mut in_fd);
                } else {
                    while in_offset < input_bytes.len() {
                        let remaining = &input_bytes[in_offset..];
                        let written = libc::write(
                            in_fd,
                            remaining.as_ptr() as *const libc::c_void,
                            remaining.len(),
                        );
                        if written > 0 {
                            in_offset += written as usize;
                        } else {
                            let err = std::io::Error::last_os_error();
                            if err.raw_os_error() == Some(libc::EAGAIN)
                                || err.raw_os_error() == Some(libc::EWOULDBLOCK)
                            {
                                break;
                            }
                            close_fd(&mut in_fd);
                            break;
                        }
                    }
                    if in_offset >= input_bytes.len() {
                        close_fd(&mut in_fd);
                    }
                }
            }

            if out_fd >= 0 && (fds[0].revents & (libc::POLLIN | libc::POLLHUP | libc::POLLERR)) != 0
            {
                let n = libc::read(out_fd, buf.as_mut_ptr() as *mut libc::c_void, buf.len());
                if n > 0 {
                    let chunk = &buf[..n as usize];
                    if output_limit_bytes > 0 && stdout_buf.len() + chunk.len() > output_limit_bytes
                    {
                        let remaining = output_limit_bytes.saturating_sub(stdout_buf.len());
                        stdout_buf.extend_from_slice(&chunk[..remaining]);
                        output_exceeded = true;
                        kill_process_group(pid);
                        break;
                    }
                    stdout_buf.extend_from_slice(chunk);
                } else {
                    close_fd(&mut out_fd);
                }
            }

            if err_fd >= 0 && (fds[1].revents & (libc::POLLIN | libc::POLLHUP | libc::POLLERR)) != 0
            {
                let n = libc::read(err_fd, buf.as_mut_ptr() as *mut libc::c_void, buf.len());
                if n > 0 {
                    let chunk = &buf[..n as usize];
                    if output_limit_bytes > 0 && stderr_buf.len() + chunk.len() > output_limit_bytes
                    {
                        let remaining = output_limit_bytes.saturating_sub(stderr_buf.len());
                        stderr_buf.extend_from_slice(&chunk[..remaining]);
                        output_exceeded = true;
                        kill_process_group(pid);
                        break;
                    }
                    stderr_buf.extend_from_slice(chunk);
                } else {
                    close_fd(&mut err_fd);
                }
            }
        }

        close_fd(&mut in_fd);
        close_fd(&mut out_fd);
        close_fd(&mut err_fd);

        let mut status: libc::c_int = 0;
        let mut rusage: libc::rusage = std::mem::zeroed();

        libc::wait4(pid, &mut status, 0, &mut rusage);

        let user_cpu_ms =
            (rusage.ru_utime.tv_sec as f64 * 1000.0) + (rusage.ru_utime.tv_usec as f64 / 1000.0);
        let sys_cpu_ms =
            (rusage.ru_stime.tv_sec as f64 * 1000.0) + (rusage.ru_stime.tv_usec as f64 / 1000.0);
        let total_cpu_time_ms = user_cpu_ms + sys_cpu_ms;

        #[cfg(target_os = "macos")]
        let peak_memory_bytes = rusage.ru_maxrss as u64;
        #[cfg(not(target_os = "macos"))]
        let peak_memory_bytes = (rusage.ru_maxrss as u64) * 1024;

        let mut status_str = "OK".to_string();
        let mut exit_code = 0;
        let mut error_message = None;

        if libc::WIFEXITED(status) {
            exit_code = libc::WEXITSTATUS(status);
            if exit_code != 0 {
                status_str = "RUNTIME_ERROR".to_string();
            }
        } else if libc::WIFSIGNALED(status) {
            let sig = libc::WTERMSIG(status);
            exit_code = 128 + sig;
            if sig == libc::SIGXCPU || sig == libc::SIGKILL {
                status_str = "TIME_LIMIT_EXCEEDED".to_string();
            } else if sig == libc::SIGSEGV {
                if peak_memory_bytes >= (memory_limit_mb * 1024 * 1024) {
                    status_str = "MEMORY_LIMIT_EXCEEDED".to_string();
                } else {
                    status_str = "RUNTIME_ERROR".to_string();
                }
            } else {
                status_str = "RUNTIME_ERROR".to_string();
            }
        }

        if output_exceeded {
            status_str = "OUTPUT_LIMIT_EXCEEDED".to_string();
            error_message = Some(format!(
                "Output limit exceeded ({} bytes)",
                output_limit_bytes
            ));
        } else if timed_out || total_cpu_time_ms > (time_limit_ms as f64) {
            status_str = "TIME_LIMIT_EXCEEDED".to_string();
        }

        RawExecutionResult {
            status: status_str,
            exit_code,
            cpu_time_ms: total_cpu_time_ms,
            peak_memory_bytes,
            stdout: String::from_utf8_lossy(&stdout_buf).to_string(),
            stderr: String::from_utf8_lossy(&stderr_buf).to_string(),
            error_message,
        }
    }
}
