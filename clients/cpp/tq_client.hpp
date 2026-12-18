#pragma once

// Minimal tqdaemon client helpers for C++ task scripts.
// Zero external dependencies — copy this single header into any project.
//
// Quick-start:
//   #include "tq_client.hpp"
//   tq::progress(50.0, "halfway");
//   tq::maybe_suspend();  // cooperative pause check
//
//   // W8.2: progress loop helper
//   std::vector<Item> items = ...;
//   for (auto& item : tq::progress_range(items, "processing")) { ... }
//
//   // Checkpoint cadence: work units OR ~10 min; reset both after save
//   tq::CheckpointCadence cadence(/*every_n_units=*/1000);
//   if (cadence.note_work()) { /* write checkpoint */ cadence.reset(); }
//
// Progress lines must match the daemon regex: \((\d+(?:\.\d+)?)%\)
// Cooperative suspend: exit with EXIT_SUSPENDED (75).

#include <algorithm>
#include <cctype>
#include <chrono>
#include <cstdio>
#include <cstdlib>
#include <fstream>
#include <functional>
#include <iomanip>
#include <iostream>
#include <initializer_list>
#include <iterator>
#include <optional>
#include <sstream>
#include <stdexcept>
#include <string>
#include <string_view>
#include <thread>
#include <utility>
#include <vector>

#if defined(_WIN32)
// Declared here so the header does not pull in <windows.h> (same signature, so including it later is fine).
extern "C" __declspec(dllimport) int __stdcall MoveFileExA(const char* existing, const char* replacement,
                                                           unsigned long flags);
#endif

namespace tq {

inline constexpr int EXIT_SUSPENDED = 75;

// Fixed notation: the default stream format can print 1e-05, which the daemon regex does not match.
inline std::string format_pct(double pct) {
  if (!(pct >= 0.0)) pct = 0.0;  // also maps NaN to 0
  if (pct > 100.0) pct = 100.0;
  std::ostringstream ss;
  ss << std::fixed << std::setprecision(2) << pct;
  return ss.str();
}

inline void progress(double pct, std::string_view msg = {}) {
  if (!msg.empty()) {
    std::cout << msg << " (" << format_pct(pct) << "%)" << std::endl;
  } else {
    std::cout << "(" << format_pct(pct) << "%)" << std::endl;
  }
  std::cout.flush();
}

// One JSON object of numbers. Keys are JSON-escaped.
inline std::string json_numbers(std::initializer_list<std::pair<std::string_view, double>> fields) {
  std::ostringstream ss;
  ss << "{";
  bool first = true;
  for (const auto& kv : fields) {
    if (!first) ss << ",";
    first = false;
    ss << '"';
    for (char c : kv.first) {
      if (c == '"' || c == '\\') ss << '\\' << c;
      else if (static_cast<unsigned char>(c) >= 0x20) ss << c;
    }
    ss << "\":" << std::setprecision(10) << kv.second;
  }
  ss << "}";
  return ss.str();
}

// Structured metrics: prints `TQ_METRIC {"loss":0.124,"epoch":3}`; the daemon merges keys into
// runs.metrics_json (last value per key wins).
inline void metric(std::initializer_list<std::pair<std::string_view, double>> fields) {
  if (fields.size() == 0) return;
  std::cout << "TQ_METRIC " << json_numbers(fields) << std::endl;
}

// Appends one JSON line to TQ_METRICS_PATH without touching stdout (local runs). "pct" is progress,
// a non-zero "checkpoint" marks a save, other keys are metrics. A no-op outside a tq run.
inline void report_metrics(std::initializer_list<std::pair<std::string_view, double>> fields) {
  const char* path = std::getenv("TQ_METRICS_PATH");
  if (!path || !*path || fields.size() == 0) return;
  std::ofstream out(path, std::ios::app | std::ios::binary);
  out << json_numbers(fields) + "\n";
}

inline const char* env_or_null(const char* key) {
  return std::getenv(key);
}

inline std::optional<std::string> poll_control() {
  const char* path = std::getenv("TQ_CONTROL_FILE");
  if (!path || !*path) {
    return std::nullopt;
  }
  std::ifstream in(path);
  if (!in) {
    return std::nullopt;
  }
  std::ostringstream ss;
  ss << in.rdbuf();
  const std::string raw = ss.str();
  // Minimal JSON: look for "action" : "..."
  const std::string key = "\"action\"";
  const auto pos = raw.find(key);
  if (pos == std::string::npos) {
    return std::nullopt;
  }
  const auto colon = raw.find(':', pos + key.size());
  if (colon == std::string::npos) {
    return std::nullopt;
  }
  const auto q1 = raw.find('"', colon + 1);
  if (q1 == std::string::npos) {
    return std::nullopt;
  }
  const auto q2 = raw.find('"', q1 + 1);
  if (q2 == std::string::npos) {
    return std::nullopt;
  }
  return raw.substr(q1 + 1, q2 - q1 - 1);
}

/** Callbacks run just before a cooperative suspend exits 75 (save your checkpoint there). */
inline std::vector<std::function<void()>>& on_suspend_callbacks() {
  static std::vector<std::function<void()>> callbacks;
  return callbacks;
}

/** Register fn to run before the suspend exit; callbacks run in registration order. */
inline void on_suspend(std::function<void()> fn) { on_suspend_callbacks().push_back(std::move(fn)); }

/** "at_checkpoint" when a preemptible run may finish its unit and save before exiting, else "suspend". */
inline std::string suspend_mode() {
  const char* path = std::getenv("TQ_CONTROL_FILE");
  if (!path || !*path) return "suspend";
  std::ifstream in(path);
  if (!in) return "suspend";
  std::ostringstream ss;
  ss << in.rdbuf();
  return ss.str().find("\"at_checkpoint\"") != std::string::npos ? "at_checkpoint" : "suspend";
}

[[noreturn]] inline void request_suspend_exit() {
  for (auto& fn : on_suspend_callbacks()) {
    try {
      fn();
    } catch (const std::exception& e) {
      std::cerr << "on_suspend callback failed: " << e.what() << std::endl;
    } catch (...) {
      std::cerr << "on_suspend callback failed" << std::endl;
    }
  }
  std::cout << "cooperative suspend requested; exiting " << EXIT_SUSPENDED << std::endl;
  std::cout.flush();
  std::exit(EXIT_SUSPENDED);
}

inline std::optional<double> hold_until() {
  const char* path = std::getenv("TQ_CONTROL_FILE");
  if (!path || !*path) return std::nullopt;
  std::ifstream in(path);
  if (!in) return std::nullopt;
  std::ostringstream ss;
  ss << in.rdbuf();
  const std::string raw = ss.str();
  const std::string key = "\"until\"";
  const auto pos = raw.find(key);
  if (pos == std::string::npos) return std::nullopt;
  const auto colon = raw.find(':', pos + key.size());
  if (colon == std::string::npos) return std::nullopt;
  try {
    return std::stod(raw.substr(colon + 1));
  } catch (...) {
    return std::nullopt;
  }
}

/** Sleep while control action is hold and until is in the future. Suspend wins. */
inline bool maybe_hold(double sleep_sec = 1.0) {
  auto action = poll_control();
  if (action && *action == "suspend") {
    request_suspend_exit();
  }
  if (!action || *action != "hold") {
    return false;
  }
  auto until = hold_until();
  if (!until) return false;
  using clock = std::chrono::system_clock;
  const auto now_sec = std::chrono::duration<double>(clock::now().time_since_epoch()).count();
  if (now_sec >= *until) return false;
  std::cout << "cooperative hold until " << static_cast<long long>(*until) << "; idling" << std::endl;
  while (true) {
    action = poll_control();
    if (!action || *action != "hold") return true;
    if (*action == "suspend") request_suspend_exit();
    until = hold_until();
    if (!until) return true;
    const auto now2 = std::chrono::duration<double>(clock::now().time_since_epoch()).count();
    if (now2 >= *until) return true;
    const double wait = std::min(sleep_sec, std::max(0.05, *until - now2));
    std::this_thread::sleep_for(std::chrono::duration<double>(wait));
  }
}

inline void maybe_suspend() {
  auto action = poll_control();
  if (action && *action == "suspend") {
    request_suspend_exit();
  }
  maybe_hold();
}

/** Runner-injected identity vars (empty string when unset). */
inline std::string env_or_empty(const char* key) {
  const char* v = std::getenv(key);
  return v ? std::string(v) : std::string();
}

inline void env_info(bool print_it = false) {
  if (!print_it) return;
  std::cout << "TQ_HOME=" << env_or_empty("TQ_HOME") << "\n"
            << "TQ_PROJECT=" << env_or_empty("TQ_PROJECT") << "\n"
            << "TQ_TASK_ID=" << env_or_empty("TQ_TASK_ID") << "\n"
            << "TQ_CONTROL_FILE=" << env_or_empty("TQ_CONTROL_FILE") << "\n"
            << "TQ_OPERATOR=" << env_or_empty("TQ_OPERATOR") << "\n"
            << "TQ_DRY_RUN=" << env_or_empty("TQ_DRY_RUN") << std::endl;
}

/** Operator who started the run (``TQ_OPERATOR``; empty when unset). */
inline std::string operator_name() { return env_or_empty("TQ_OPERATOR"); }

/** True when the runner set ``TQ_DRY_RUN`` to a truthy value (``1``/``true``/``yes``): plan, do not write. */
inline bool dry_run() {
  std::string v = env_or_empty("TQ_DRY_RUN");
  std::transform(v.begin(), v.end(), v.begin(), [](unsigned char c) { return static_cast<char>(std::tolower(c)); });
  return v == "1" || v == "true" || v == "yes" || v == "on";
}

/** Fail fast when no usable GPU is present (YAML ``--require-gpu`` convention, same as the Python client).

    Runs ``nvidia-smi -L``; on failure prints ``require_gpu: ...`` and exits with ``exit_code``. */
inline void require_gpu(int exit_code = 2) {
#if defined(_WIN32)
  FILE* p = _popen("nvidia-smi -L 2>&1", "r");
#else
  FILE* p = popen("nvidia-smi -L 2>&1", "r");
#endif
  if (!p) {
    std::cout << "require_gpu: cannot run nvidia-smi" << std::endl;
    std::exit(exit_code);
  }
  std::string out;
  char buf[256];
  while (std::fgets(buf, sizeof buf, p)) out += buf;
#if defined(_WIN32)
  const int rc = _pclose(p);
#else
  const int rc = pclose(p);
#endif
  if (rc == 0 && out.find("GPU") != std::string::npos) return;
  while (!out.empty() && (out.back() == '\n' || out.back() == '\r')) out.pop_back();
  std::cout << "require_gpu: nvidia-smi -L failed (rc=" << rc << "): " << out << std::endl;
  std::exit(exit_code);
}

/** Atomic JSON checkpoint write (tmp + rename). ``payload_json`` must be valid JSON text. */
inline void save_checkpoint(const std::string& path, const std::string& payload_json) {
  const std::string tmp = path + ".tmp";
  {
    std::ofstream out(tmp, std::ios::binary | std::ios::trunc);
    if (!out) {
      throw std::runtime_error("save_checkpoint: cannot open " + tmp);
    }
    out << payload_json;
    out.flush();
  }
  // Atomic replace of an existing destination. Retry briefly: a reader or virus scanner holding the
  // destination open makes it fail transiently on Windows (same policy as the Python client).
  for (int i = 0; i < 10; ++i) {
#if defined(_WIN32)
    if (MoveFileExA(tmp.c_str(), path.c_str(), 0x1 /* MOVEFILE_REPLACE_EXISTING */) != 0) {
      std::cout << "TQ_CHECKPOINT" << std::endl;  // daemon: work so far survives a stop
      return;
    }
#else
    if (std::rename(tmp.c_str(), path.c_str()) == 0) {
      std::cout << "TQ_CHECKPOINT" << std::endl;  // daemon: work so far survives a stop
      return;
    }
#endif
    std::this_thread::sleep_for(std::chrono::milliseconds(50 * (i + 1)));
  }
  std::remove(tmp.c_str());
  throw std::runtime_error("save_checkpoint: rename failed for " + path);
}

inline std::optional<std::string> load_checkpoint(const std::string& path) {
  std::ifstream in(path, std::ios::binary);
  if (!in) return std::nullopt;
  std::ostringstream ss;
  ss << in.rdbuf();
  return ss.str();
}

// Dual-trigger checkpoint gate: work units OR wall time since last reset.
// Call save then reset() when due. Force-saves (suspend / SIGTERM) always write,
// then reset() — they do not go through due().
class CheckpointCadence {
 public:
  explicit CheckpointCadence(std::size_t every_n_units,
                             double every_sec = 600.0)
      : every_n_units_(every_n_units), every_sec_(every_sec), units_(0),
        t0_(std::chrono::steady_clock::now()) {
    if (every_n_units_ < 1) {
      throw std::invalid_argument("every_n_units must be >= 1");
    }
    if (every_sec_ <= 0.0) {
      throw std::invalid_argument("every_sec must be > 0");
    }
  }

  // Add work units and return whether a checkpoint is due (does not reset).
  bool note_work(std::size_t n = 1) {
    units_ += n;
    return due();
  }

  // True if work or time threshold is met since last reset().
  bool due() const {
    if (units_ >= every_n_units_) {
      return true;
    }
    const auto elapsed = std::chrono::steady_clock::now() - t0_;
    const double sec =
        std::chrono::duration<double>(elapsed).count();
    return sec >= every_sec_;
  }

  // Clear work counter and restart the timer (call after a successful save).
  void reset() {
    units_ = 0;
    t0_ = std::chrono::steady_clock::now();
  }

 private:
  std::size_t every_n_units_;
  double every_sec_;
  std::size_t units_;
  std::chrono::steady_clock::time_point t0_;
};

// W8.2: progress_range — iterate a container while reporting progress each step.
// Usage: for (auto& x : tq::progress_range(vec, "training")) { ... }
template <typename Container>
struct ProgressRange {
  const Container& items;
  std::string msg;

  struct Iterator {
    using InnerIt = decltype(std::begin(std::declval<const Container&>()));
    InnerIt it, end;
    std::size_t idx, total;
    std::string msg;
    std::size_t suspend_every;  // check maybe_suspend() every N increments

    Iterator& operator++() {
      ++it; ++idx;
      if (it != end) {
        double pct = total > 0 ? (idx * 100.0 / total) : 0.0;
        if (!msg.empty()) std::cout << msg << " (" << format_pct(pct) << "%)" << std::endl;
        else              std::cout << "(" << format_pct(pct) << "%)" << std::endl;
        if (suspend_every > 0 && idx % suspend_every == 0) maybe_suspend();
      } else {
        if (!msg.empty()) std::cout << msg << " (100%)" << std::endl;
        else              std::cout << "(100%)" << std::endl;
        maybe_suspend();
      }
      return *this;
    }
    auto& operator*() const { return *it; }
    bool operator!=(const Iterator& o) const { return it != o.it; }
  };

  Iterator begin() const {
    std::size_t n = static_cast<std::size_t>(std::distance(std::begin(items), std::end(items)));
    auto it = std::begin(items);
    if (it != std::end(items)) {
      if (!msg.empty()) std::cout << msg << " (0%)" << std::endl;
      else              std::cout << "(0%)" << std::endl;
      maybe_suspend();
    }
    return {it, std::end(items), 0, n, msg, suspend_every};
  }
  Iterator end() const {
    std::size_t n = static_cast<std::size_t>(std::distance(std::begin(items), std::end(items)));
    return {std::end(items), std::end(items), n, n, msg, suspend_every};
  }

  std::size_t suspend_every{100};
};

template <typename Container>
ProgressRange<Container> progress_range(const Container& c, std::string_view msg = {},
                                        std::size_t suspend_every = 100) {
  return {c, std::string(msg), suspend_every};
}

// ProgressRange keeps a reference: a temporary container would dangle, so rvalues are rejected.
template <typename Container>
void progress_range(const Container&& c, std::string_view msg = {},
                    std::size_t suspend_every = 100) = delete;

}  // namespace tq
