//! The Windows calls the monitor needs: the process list with command lines, and who listens on which TCP port.
use std::collections::HashMap;
use std::mem::{size_of, zeroed};

use windows_sys::Wdk::System::Threading::{NtQueryInformationProcess, ProcessCommandLineInformation};
use windows_sys::Win32::Foundation::{CloseHandle, FILETIME, INVALID_HANDLE_VALUE, UNICODE_STRING};
use windows_sys::Win32::NetworkManagement::IpHelper::{
    GetExtendedTcpTable, MIB_TCP6ROW_OWNER_PID, MIB_TCPROW_OWNER_PID, MIB_TCP_STATE_LISTEN, TCP_TABLE_OWNER_PID_LISTENER,
};
use windows_sys::Win32::Networking::WinSock::{AF_INET, AF_INET6};
use windows_sys::Win32::System::Diagnostics::ToolHelp::{
    CreateToolhelp32Snapshot, Process32FirstW, Process32NextW, PROCESSENTRY32W, TH32CS_SNAPPROCESS,
};
use windows_sys::Win32::System::ProcessStatus::{K32GetProcessMemoryInfo, PROCESS_MEMORY_COUNTERS, PROCESS_MEMORY_COUNTERS_EX};
use windows_sys::Win32::System::Threading::{GetCurrentProcess, GetProcessTimes, GetSystemTimes, OpenProcess, PROCESS_QUERY_LIMITED_INFORMATION};

pub struct ProcEntry {
    pub pid: u32,
    /// Lower-case file name, such as "node.exe".
    pub exe: String,
}

/// Every process: one Toolhelp snapshot (a few ms for ~600 processes).
pub fn processes() -> Vec<ProcEntry> {
    let mut out = Vec::with_capacity(700);
    unsafe {
        let snap = CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0);
        if snap == INVALID_HANDLE_VALUE {
            return out;
        }
        let mut e: PROCESSENTRY32W = zeroed();
        e.dwSize = size_of::<PROCESSENTRY32W>() as u32;
        let mut ok = Process32FirstW(snap, &mut e);
        while ok != 0 {
            let len = e.szExeFile.iter().position(|&c| c == 0).unwrap_or(e.szExeFile.len());
            out.push(ProcEntry { pid: e.th32ProcessID, exe: String::from_utf16_lossy(&e.szExeFile[..len]).to_lowercase() });
            ok = Process32NextW(snap, &mut e);
        }
        CloseHandle(snap);
    }
    out
}

pub struct Process {
    pub name: String,
    pub command: String,
    /// Unix seconds; 0 when it may not be read.
    pub started: f64,
}

/// Who listens where and what runs, taken at one moment.
#[derive(Default)]
pub struct Scan {
    pub listeners: HashMap<u16, Vec<u32>>,
    pub procs: HashMap<u32, Process>,
}

pub fn scan() -> Scan {
    let procs = processes().into_iter().map(|p| {
        let (command, started) = about(p.pid);
        (p.pid, Process { name: p.exe, command, started })
    });
    Scan { procs: procs.collect(), listeners: listeners() }
}

/// (command line, start time) of one process; blank and 0 for one that may not be read.
fn about(pid: u32) -> (String, f64) {
    unsafe {
        let handle = OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, 0, pid);
        if handle.is_null() {
            return (String::new(), 0.0);
        }
        let (mut c, mut e, mut k, mut u): (FILETIME, FILETIME, FILETIME, FILETIME) = (zeroed(), zeroed(), zeroed(), zeroed());
        let mut started = 0.0;
        if GetProcessTimes(handle, &mut c, &mut e, &mut k, &mut u) != 0 {
            let ticks = (u64::from(c.dwHighDateTime) << 32) | u64::from(c.dwLowDateTime);
            started = ticks as f64 / 1e7 - 11_644_473_600.0;
        }
        // A UNICODE_STRING followed by its text. At most 64 KB of text; u64 keeps it aligned.
        let mut buf = vec![0u64; 512];
        let mut need = 0u32;
        let mut code = NtQueryInformationProcess(handle, ProcessCommandLineInformation, buf.as_mut_ptr().cast(), (buf.len() * 8) as u32, &mut need);
        if code < 0 && need as usize > buf.len() * 8 && need < 70_000 {
            buf = vec![0u64; need as usize / 8 + 1];
            code = NtQueryInformationProcess(handle, ProcessCommandLineInformation, buf.as_mut_ptr().cast(), (buf.len() * 8) as u32, &mut need);
        }
        CloseHandle(handle);
        let mut command = String::new();
        if code >= 0 {
            let s = &*(buf.as_ptr() as *const UNICODE_STRING);
            if !s.Buffer.is_null() {
                command = String::from_utf16_lossy(std::slice::from_raw_parts(s.Buffer, s.Length as usize / 2));
            }
        }
        (command, started)
    }
}

/// TCP port -> processes listening on it (IPv4 and IPv6, any local address).
pub fn listeners() -> HashMap<u16, Vec<u32>> {
    let mut out: HashMap<u16, Vec<u32>> = HashMap::new();
    for family in [AF_INET, AF_INET6] {
        let mut size = 0u32;
        unsafe {
            GetExtendedTcpTable(std::ptr::null_mut(), &mut size, 0, u32::from(family), TCP_TABLE_OWNER_PID_LISTENER, 0);
        }
        if size == 0 {
            continue;
        }
        // The table can grow between the two calls; ask with room to spare. u64 keeps the rows aligned.
        let mut buf = vec![0u64; (size as usize + 4096) / 8 + 1];
        let mut size = (buf.len() * 8) as u32;
        let rc = unsafe {
            GetExtendedTcpTable(buf.as_mut_ptr().cast(), &mut size, 0, u32::from(family), TCP_TABLE_OWNER_PID_LISTENER, 0)
        };
        if rc != 0 {
            continue;
        }
        let base = buf.as_ptr().cast::<u8>();
        let count = unsafe { *(base as *const u32) } as usize;
        // MIB_TCPTABLE_OWNER_PID / MIB_TCP6TABLE_OWNER_PID: a u32 count, then the rows (4-byte aligned).
        let rows = unsafe { base.add(4) };
        for i in 0..count {
            let (state, port, pid) = unsafe {
                if family == AF_INET {
                    let r = &*(rows as *const MIB_TCPROW_OWNER_PID).add(i);
                    (r.dwState, r.dwLocalPort, r.dwOwningPid)
                } else {
                    let r = &*(rows as *const MIB_TCP6ROW_OWNER_PID).add(i);
                    (r.dwState, r.dwLocalPort, r.dwOwningPid)
                }
            };
            if state as i32 != MIB_TCP_STATE_LISTEN {
                continue;
            }
            // The port is in network byte order in the low 16 bits.
            let port = u16::from_be(port as u16);
            let list = out.entry(port).or_default();
            if !list.contains(&pid) {
                list.push(pid);
            }
        }
    }
    out
}

/// The PC's (idle, total) processor time since it started, all cores together, in 100 ns.
pub fn processor_times() -> (u64, u64) {
    unsafe {
        let (mut idle, mut kernel, mut user): (FILETIME, FILETIME, FILETIME) = (zeroed(), zeroed(), zeroed());
        if GetSystemTimes(&mut idle, &mut kernel, &mut user) == 0 {
            return (0, 0);
        }
        let n = |t: FILETIME| u64::from(t.dwHighDateTime) << 32 | u64::from(t.dwLowDateTime);
        (n(idle), n(kernel) + n(user)) // "kernel" holds the idle time as well
    }
}

/// This process's (private, working set) memory in MB, for /healthz.
pub fn memory_mb() -> (f64, f64) {
    unsafe {
        let mut m: PROCESS_MEMORY_COUNTERS_EX = zeroed();
        m.cb = size_of::<PROCESS_MEMORY_COUNTERS_EX>() as u32;
        K32GetProcessMemoryInfo(GetCurrentProcess(), (&mut m as *mut PROCESS_MEMORY_COUNTERS_EX).cast::<PROCESS_MEMORY_COUNTERS>(), m.cb);
        let mb = |b: usize| (b as f64 / 104_857.6).round() / 10.0;
        (mb(m.PrivateUsage), mb(m.WorkingSetSize))
    }
}
