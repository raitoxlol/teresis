// teresis-agent: the agent memory server as one program, with no Python.
// It speaks MCP over stdio and gives the same tools, checks and journal as
// `teresis agent`.
#include <cstdio>
#include <cstdlib>
#include <cerrno>
#include <filesystem>
#include <functional>
#include <map>
#include <unistd.h>
#include "guard.h"
#include "json.h"
#include "model.h"
#include "store.h"

using namespace teresis::agent;

namespace {
constexpr std::size_t line_limit = 8 << 20;
constexpr auto query_prefix = "Represent this sentence for searching relevant passages: ";

struct UnknownTool {};
struct Usage : std::invalid_argument { using std::invalid_argument::invalid_argument; };

Json record(const Record& r) {
    return {{"id", r.id}, {"key", r.key}, {"text", r.text}, {"inputs", Json::list(r.inputs)}};
}
template <class T, class F>
Json each(const std::vector<T>& values, F&& make) {
    std::vector<Json> out;
    out.reserve(values.size());
    for (const auto& v : values) out.push_back(make(v));
    return Json::list(std::move(out));
}

struct Models {
    std::unique_ptr<Model> encoder, reader;
    Models() = default;
    Models(const std::string& folder, bool fast) {
        namespace fs = std::filesystem;
        const auto embed = fs::path(folder) / "embed", read = fs::path(folder) / (fast ? "fast" : "reader");
        if (!fs::is_directory(embed) || !fs::is_directory(read))
            throw std::invalid_argument("no models in " + folder + ". Run: teresis agent-models --dir " + folder);
        encoder = std::make_unique<Model>(embed.string());
        reader = std::make_unique<Model>(read.string());
        if (encoder->reads()) throw std::invalid_argument("this model scores passages. Use it as the reader");
        if (!reader->reads()) throw std::invalid_argument("the reader must be a model that scores passages");
    }
};

class Server {
public:
    // Everything that can be refused is checked before the journal is created.
    Server(const std::string& path, std::string branch, std::string session, Models models)
        : branch_(std::move(branch)), session_(std::move(session)), encoder_(std::move(models.encoder)),
          reader_(std::move(models.reader)), store_((checked(session_), path)) {
        const auto* enabled = std::getenv("TERESIS_AGENT_PASSAGES");
        const auto* reasoning = std::getenv("TERESIS_AGENT_REASONING");
        reasoning_ = reasoning && std::string_view(reasoning) == "1";
        passages_ = reasoning_ || (enabled && std::string_view(enabled) == "1");
        store_.status(branch_, session_);
    }

    // The reply to one line, or nothing when none is owed.
    std::string answer(std::string_view line) {
        Json message;
        try {
            message = JsonReader::read(line);
        } catch (const std::invalid_argument&) {
            return reply({}, "error", {{"code", -32700}, {"message", "parse error"}});
        }
        const auto* id = message.find("id");
        const bool wants = id && id->kind != Json::null;
        const auto* version = message.find("jsonrpc");
        const auto* method = message.find("method");
        if (message.kind != Json::object || !version || version->kind != Json::string || version->text != "2.0" || !method
            || method->kind != Json::string) {
            if (message.kind == Json::object && !wants) return {};
            return reply(wants ? *id : Json{}, "error", {{"code", -32600}, {"message", "invalid request"}});
        }
        if (!wants) return {};
        const auto error = [&](int code, std::string text) {
            return reply(*id, "error", {{"code", code}, {"message", std::move(text)}});
        };
        try {
            const auto* given = message.find("params");
            const Json missing;
            const Json& params = given && !given->blank() ? *given : missing;
            if (params.kind != Json::null && params.kind != Json::object) return error(-32602, "params must be an object");
            if (method->text == "initialize") return reply(*id, "result", hello(params));
            if (method->text == "ping") return reply(*id, "result", Json::ready("{}"));
            if (method->text == "tools/list") {
                const auto tools = reasoning_ ? shared::tools_with_reasoning : passages_ ? shared::tools_with_passages : shared::tools;
                return reply(*id, "result", {{"tools", Json::ready(tools)}});
            }
            if (method->text == "resources/list") return reply(*id, "result", {{"resources", Json::list<Json>({})}});
            if (method->text == "prompts/list") return reply(*id, "result", {{"prompts", Json::list<Json>({})}});
            if (method->text != "tools/call") return error(-32601, "method not found: " + method->text);
            const auto* name = params.find("name");
            if (!name || name->kind != Json::string || name->text.empty()) return error(-32602, "tools/call needs a tool name");
            try {
                const auto* args = params.find("arguments");
                const Json empty = Json::empty();
                auto data = call(name->text, args && !args->blank() ? *args : empty);
                auto result = Json::empty();
                result.fields.emplace_back("content", content(dump(data, true)));
                result.fields.emplace_back("structuredContent", std::move(data));
                result.fields.emplace_back("isError", false);
                return reply(*id, "result", std::move(result));
            } catch (const UnknownTool&) {
                return error(-32602, "unknown tool: " + name->text);
            } catch (const std::length_error& e) {
                return refused(*id, e.what());
            } catch (const std::invalid_argument& e) {
                return refused(*id, e.what());
            }
        } catch (const std::exception& e) {
            return error(-32603, e.what());
        }
    }

private:
    static std::string reply(const Json& id, const char* kind, Json body) {
        Json envelope{{"jsonrpc", "2.0"}, {"id", id}};
        envelope.fields.emplace_back(kind, std::move(body));
        return dump(envelope, false);
    }
    static Json content(std::string text) {
        return Json::list<Json>({{{"type", "text"}, {"text", std::move(text)}}});
    }
    static std::string refused(const Json& id, const std::string& why) {
        return reply(id, "result", {{"content", content("error: " + why)}, {"isError", true}});
    }
    static Json hello(const Json& params) {
        std::string_view chosen = shared::protocols[0];
        const auto* want = params.find("protocolVersion");
        for (const auto known : shared::protocols) if (want && want->kind == Json::string && want->text == known) chosen = known;
        return {{"protocolVersion", chosen}, {"capabilities", {{"tools", {{"listChanged", false}}}}},
                {"serverInfo", {{"name", "teresis"}, {"version", shared::version}}}, {"instructions", shared::instructions}};
    }

    const std::string& checked(const std::string& value) const {
        std::u32string text;
        if (!decode(value, text)) throw std::invalid_argument("text must be valid Unicode");
        if (text.size() > 4000 || std::all_of(text.begin(), text.end(), is_space))
            throw std::invalid_argument("expected 1 to 4000 characters");
        if (guard_.secret(text)) throw std::invalid_argument("remove secrets before using memory");
        if (const auto hit = guard_.threat(text); !hit.empty()) {
            std::string why(shared::threat_reply);
            throw std::invalid_argument(why.replace(why.find('%'), 1, hit));
        }
        return value;
    }
    const std::string& checked(const Json& value) const {
        if (value.kind != Json::string) throw std::invalid_argument("expected 1 to 4000 characters");
        return checked(value.text);
    }

    Json resolve(const Json& args) {
        const auto& path = *args.find("relations");
        if (path.kind != Json::array || path.items.empty() || path.items.size() > 50)
            throw std::invalid_argument("expected 1 to 50 relations");
        const auto& scope = checked(*args.find("scope"));
        const auto& subject = checked(*args.find("subject"));
        std::vector<std::string> relations;
        for (const auto& v : path.items) relations.push_back(checked(v));
        const auto proof = store_.resolve(branch_, scope, subject, relations);
        for (const auto& key : proof.keys) checked(key);
        auto report = [&](const Report& r) {
            return Json{{"key", r.key}, {"id", r.id}, {"text", r.id ? checked(r.text) : ""},
                        {"offset", r.offset ? Json(std::uint64_t{*r.offset}) : Json{}}};
        };
        auto step = [&](const Step& s) {
            return Json{{"subject", s.subject}, {"relation", s.relation}, {"key", s.key}, {"id", s.id},
                        {"reports", each(s.reports, report)}};
        };
        return {{"revision", proof.revision}, {"status", proof.status},
                {"value", proof.value ? Json(*proof.value) : Json{}}, {"keys", Json::list(proof.keys)},
                {"inputs", proof.inputs ? Json::list(*proof.inputs) : Json{}}, {"steps", each(proof.steps, step)}};
    }

    Entry citation(const Json& args) {
        const auto& quotes = *args.find("quotes");
        if (quotes.kind != Json::array || quotes.items.empty() || quotes.items.size() > 99)
            throw std::invalid_argument("expected 1 to 99 quotes");
        std::vector<Report> reports;
        for (const auto& q : quotes.items) {
            std::uint64_t id = 0, offset = 0;
            if (q.kind != Json::object || q.fields.size() != 4 || !q.find("id") || !q.find("key") ||
                !q.find("text") || !q.find("offset") || !q.find("id")->whole(UINT32_MAX, id) || !id ||
                !q.find("offset")->whole(INT64_MAX, offset))
                throw std::invalid_argument("invalid quote");
            reports.push_back({static_cast<Id>(id), checked(*q.find("key")), checked(*q.find("text")), offset});
        }
        const auto& scope = checked(*args.find("scope"));
        const auto& subject = checked(*args.find("subject"));
        auto entry = Entry::quoted_relation(scope, subject, checked(*args.find("relation")), reports);
        checked(entry.key);
        checked(entry.text);
        return entry;
    }

    Json call(const std::string& name, const Json& args) {
        static const std::map<std::string, std::vector<std::string>, std::less<>> fields{
            {"memory_resolve", {"scope", "subject", "relations"}},
            {"memory_cite", {"request", "receipt", "scope", "subject", "relation", "quotes"}},
            {"memory_interval", {"start_key", "end_key"}}, {"memory_timeline", {"scope"}},
            {"memory_conversation", {"query"}},
            {"memory_sync", {}}, {"memory_passages", {"query"}}, {"memory_find", {"query"}}, {"memory_context", {"query"}},
            {"memory_read", {"request", "version", "keys"}},
            {"memory_work", {"request", "version", "keys"}}, {"memory_suggest", {"key"}},
            {"memory_ack", {"request", "version"}}, {"memory_publish", {"request", "receipt", "key", "text", "inputs"}}};
        const auto known = fields.find(name);
        if (known == fields.end() || (name == "memory_passages" && !passages_)) throw UnknownTool{};
        if (!reasoning_ && (name == "memory_resolve" || name == "memory_cite" ||
                            name == "memory_timeline" || name == "memory_interval" ||
                            name == "memory_conversation")) throw UnknownTool{};
        const auto allowed = [&](const auto& field) {
            if (name == "memory_timeline" && (field.first == "start" || field.first == "end" ||
                                             field.first == "since")) return true;
            if (name == "memory_conversation" && (field.first == "k" || field.first == "budget" ||
                                                 field.first == "speaker_first")) return true;
            if (name == "memory_passages" && (field.first == "k" || field.first == "budget" ||
                                             field.first == "prefer_complete")) return true;
            return std::find(known->second.begin(), known->second.end(), field.first) != known->second.end();
        };
        if (args.kind != Json::object || !std::all_of(args.fields.begin(), args.fields.end(), allowed)
            || !std::all_of(known->second.begin(), known->second.end(), [&](const auto& f) { return args.find(f); }))
            throw std::invalid_argument("expected exactly the declared arguments");
        Revision revision = 0;
        for (const auto* field : {"version", "receipt"})
            if (const auto* v = args.find(field); v && !v->whole((std::uint64_t{1} << 63) - 1, revision))
                throw std::invalid_argument("invalid version or receipt");

        if (name == "memory_resolve") return resolve(args);
        if (name == "memory_sync") {
            const auto state = store_.status(branch_, session_);
            return {{"version", std::max(state.head, state.receipt)}, {"receipt", state.receipt},
                    {"corrections", each(state.pending, [](const Change& c) {
                        return Json{{"before", c.before}, {"now", record(c.now)}, {"causes", each(c.causes, [](const Cause& x) {
                            return Json{{"before", x.before}, {"now", record(x.now)}};
                        })}};
                    })}};
        }
        if (name == "memory_suggest")
            return {{"suggestions", each(store_.suggest(branch_, checked(*args.find("key"))), [](const Suggestion& h) {
                return Json{{"key", h.key}, {"exact", h.exact}, {"depth", std::uint64_t{h.depth}},
                            {"support", std::uint64_t{h.support}}, {"latest", h.latest}};
            })}};
        if (name == "memory_interval" || name == "memory_timeline") {
            auto event = [](const Event& e) { return Json{{"id", e.id}, {"key", e.key}, {"date", e.date}}; };
            auto optional = [&](const std::optional<Event>& e) { return e ? event(*e) : Json{}; };
            if (name == "memory_interval") {
                const auto& start = checked(*args.find("start_key"));
                const auto x = store_.interval(branch_, start, checked(*args.find("end_key")));
                return {{"revision", x.revision}, {"days", x.days}, {"start", event(x.start)}, {"end", event(x.end)}};
            }
            Revision since = 0;
            if (auto v = args.find("since"); v && (!v->whole(INT64_MAX, since) || !since)) {
                if (v->kind != Json::number || v->text.find_first_of(".eE") != std::string::npos)
                    throw std::invalid_argument("expected an integer comparison revision");
                throw std::invalid_argument("expected a positive comparison revision");
            }
            const auto& scope = checked(*args.find("scope"));
            auto date = [&](const char* key) { auto v = args.find(key); return v ? checked(*v) : std::string{}; };
            const auto x = store_.timeline(branch_, scope, date("start"), date("end"), 0, since);
            Json data{{"revision", x.revision}, {"count", std::uint64_t{x.count}}, {"days", x.days ? Json(*x.days) : Json{}},
                      {"first", optional(x.first)}, {"last", optional(x.last)},
                      {"events", x.events ? each(*x.events, event) : Json{}}};
            if (x.delta) {
                const auto& d = *x.delta;
                auto change = [&](const EventChange& c) { return Json{{"before", optional(c.before)}, {"now", optional(c.now)}}; };
                data.fields.emplace_back("delta", Json{{"since", d.since}, {"added", std::uint64_t{d.added}},
                    {"removed", std::uint64_t{d.removed}}, {"corrected", std::uint64_t{d.corrected}},
                    {"changes", d.changes ? each(*d.changes, change) : Json{}}});
            }
            return data;
        }
        if (name == "memory_passages" || name == "memory_conversation") {
            const bool chat = name == "memory_conversation";
            std::uint64_t k = chat ? 10 : 5, budget = 4096;
            if (auto v = args.find("k"); v && (!v->whole(20, k) || !k)) throw std::invalid_argument("invalid k");
            if (auto v = args.find("budget"); v && (!v->whole(4096, budget) || !budget))
                throw std::invalid_argument("invalid budget");
            const auto& query = checked(*args.find("query"));
            const auto* option = chat ? "speaker_first" : "prefer_complete";
            const auto* prefer = args.find(option);
            if (prefer && prefer->kind != Json::boolean)
                throw std::invalid_argument(std::string(option) + " must be a boolean");
            const bool chosen = prefer && prefer->text == "true";
            const auto hits = chat ? store_.conversation(branch_, query, k, budget, 0, chosen)
                                   : store_.passages(branch_, query, k, budget, 0, chosen);
            return {{"passages", each(hits, [](const Passage& h) {
                return Json{{"key", h.key}, {"id", h.id}, {"text", h.text},
                            {"offset", std::uint64_t{h.offset}}, {"source_bytes", std::uint64_t{h.source_bytes}}};
            })}};
        }
        if (name == "memory_find")
            return {{"keys", each(find(checked(*args.find("query")), 5), [](const Record& r) { return Json(r.key); })}};
        if (name == "memory_context")
            return {{"records", Json::list(context(checked(*args.find("query"))))}};

        Command command{"", checked(*args.find("request")), branch_, session_, "", revision, {}};
        if (name == "memory_ack") {
            command.op = "ack";
            return {{"receipt", store_.commit(command).revision}};
        }
        if (name == "memory_cite") {
            command.op = "publish";
            command.entries.push_back(citation(args));
            const auto saved = publish(command);
            return {{"receipt", saved.revision}, {"saved", Json::list(saved.ids)}};
        }
        if (name == "memory_publish") {
            Entry entry;
            const auto& inputs = *args.find("inputs");
            bool good = inputs.kind == Json::array && inputs.items.size() <= 100;
            for (const auto& item : inputs.items) {
                std::uint64_t n = 0;
                if (!good || !item.whole(0xffffffff, n) || !n) { good = false; break; }
                entry.inputs.push_back(static_cast<Id>(n));
            }
            if (!good) throw std::invalid_argument("expected up to 100 input IDs");
            entry.key = checked(*args.find("key"));
            entry.text = checked(*args.find("text"));
            command.op = "publish";
            command.entries.push_back(std::move(entry));
            const auto saved = publish(command);
            return {{"receipt", saved.revision}, {"saved", Json::list(saved.ids)}};
        }
        const auto& keys = *args.find("keys");
        if (keys.kind != Json::array || keys.items.empty() || keys.items.size() > 20)
            throw std::invalid_argument("expected 1 to 20 keys");
        for (const auto& key : keys.items) {
            Entry entry;
            entry.key = checked(key);
            command.entries.push_back(std::move(entry));
        }
        command.op = name == "memory_work" ? "work" : "observe";
        const auto read = store_.commit(command);
        return {{"receipt", read.revision}, {"records", each(command.entries, [&](const Entry& e) {
            return record(store_.get(branch_, e.key, read.revision));
        })}};
    }

    std::vector<Record> find(const std::string& query, std::size_t k) {
        if (!encoder_) return store_.search(branch_, query, {}, k, 0, true);
        // A model that cannot read the question would shuffle good word matches.
        std::vector<float> vector;
        if (encoder_->understands(query)) vector = encoder_->encode({query_prefix + query}).at(0);
        return store_.recall(branch_, query, vector, k, 0, encoder_->name(), reader_->understands(query) ? reader_.get() : nullptr);
    }
    // AgentStore.context: the best 10 whole, then only the user's words, from the best 60 of 100.
    std::vector<Json> context(const std::string& query) {
        std::vector<Json> out;
        std::size_t rank = 0, left = 48000;
        for (const auto& r : find(query, 100)) {
            if (rank == 60) break;
            std::string_view text = r.text;
            if (rank++ >= 10) {
                if (text.starts_with("assistant: ")) continue;
                if (text.starts_with("user: ")) text = text.substr(0, text.find("\nassistant: "));
            }
            if (text.size() > left) break;
            left -= text.size();
            out.push_back({{"key", r.key}, {"id", r.id}, {"text", text}, {"whole", text.size() == r.text.size()}});
        }
        return out;
    }
    Result publish(Command& command) {
        if (encoder_) {
            command.target = encoder_->name();
            // A retry returns the first result without running the model again.
            if (const auto prior = store_.prior(command)) return *prior;
            command.entries[0].vector = encoder_->encode({command.entries[0].text}).at(0);
        }
        return store_.commit(command);
    }

    bool passages_ = false, reasoning_ = false;
    Guard guard_;
    std::string branch_, session_;
    std::unique_ptr<Model> encoder_, reader_;
    Store store_;
};

void send(std::string text) {
    text += '\n';
    for (std::size_t at = 0; at < text.size();) {
        const auto wrote = ::write(STDOUT_FILENO, text.data() + at, text.size() - at);
        if (wrote < 0 && errno == EINTR) continue;
        if (wrote <= 0) throw std::runtime_error("cannot write to the client");
        at += static_cast<std::size_t>(wrote);
    }
}

void serve(Server& server) {
    std::string line, block(1 << 16, '\0');
    const auto finish = [&] {
        // One byte over the limit marks a line whose rest was dropped. It cannot parse.
        const bool long_line = line.size() > line_limit;
        const bool empty = line.find_first_not_of(" \t\r\f\v") == line.npos;
        auto answer = empty ? std::string{} : server.answer(long_line ? std::string_view{} : std::string_view(line));
        line.clear();
        if (!answer.empty()) send(std::move(answer));
    };
    for (;;) {
        const auto got = ::read(STDIN_FILENO, block.data(), block.size());
        if (got < 0 && errno == EINTR) continue;
        if (got < 0) throw std::runtime_error("cannot read from the client");
        if (!got) break;
        for (std::string_view rest(block.data(), static_cast<std::size_t>(got)); !rest.empty();) {
            const auto end = rest.find('\n');
            line += rest.substr(0, std::min(end, line_limit + 1 - std::min(line.size(), line_limit + 1)));
            if (end == rest.npos) break;
            finish();
            rest.remove_prefix(end + 1);
        }
    }
    finish();
}

constexpr auto help =
    "usage: teresis-agent --db PROJECT.agent --session NAME [--branch NAME] [--models [DIR]] [--fast]\n"
    "       teresis-agent recall --db PROJECT.agent [QUERY] [-n N] [--json]\n"
    "       teresis-agent compact --db PROJECT.agent --keep-revisions N\n"
    "       teresis-agent verify --db PROJECT.agent\n"
    "\n"
    "Agent memory over MCP stdio, in one program.\n"
    "\n"
    "  --session NAME      unique, stable name for one context\n"
    "  --branch NAME       work on this branch (default: main)\n"
    "  --models [DIR]      search by meaning and reread results with local models\n"
    "                      (default: ~/.cache/teresis/agent-models)\n"
    "  --fast              with --models: use the smaller, faster reader\n"
    "  --keep-revisions N  expire older history and keep this many recent revisions\n"
    "  recall              search private main-branch facts or show recent entries\n"
    "  -n, --k N           return up to 1–100 entries (default: 8)\n"
    "  verify              check the full journal without writing or repairing it\n"
    "  --version, --help\n";

std::string default_models() {
    const char* cache = std::getenv("XDG_CACHE_HOME");
    const char* home = std::getenv("HOME");
    if (cache && *cache) return std::string(cache) + "/teresis/agent-models";
    if (!home || !*home) throw Usage("--models needs a folder when HOME is not set");
    return std::string(home) + "/.cache/teresis/agent-models";
}

std::string trimmed_query(std::string_view raw) {
    if (raw.empty()) return {};
    std::size_t first = raw.size(), last = 0, count = 0;
    for (std::size_t i = 0; i < raw.size();) {
        char32_t c;
        const auto length = character(raw, i, c);
        if (!length || ++count > 2048) throw Usage("use a search up to 2048 Unicode characters");
        if (!is_space(c)) {
            first = std::min(first, i);
            last = i + length;
        }
        i += length;
    }
    if (!last) throw Usage("expected a nonblank search");
    return std::string(raw.substr(first, last - first));
}

void recall(const std::string& db, const std::string& query, std::size_t limit, bool json) {
    Guard guard;
    std::u32string text;
    auto rows = Store::lookup_file(db, query, limit);
    const auto screen = [&] {
        std::erase_if(rows, [&](const Record& r) {
            return r.key.size() > 4096 || r.text.size() > 16000 ||
                   !decode(r.key, text) || !guard.journal_field(text, false) ||
                   !decode(r.text, text) || !guard.journal_field(text, true);
        });
    };
    const bool refill = !query.empty() && limit < 100 && rows.size() == limit;
    screen();
    if (refill && rows.size() < limit) {
        // Like JournalMemory, refill from one fresh snapshot. Never mix versions.
        rows = Store::lookup_file(db, query, std::min<std::size_t>(100, limit + 10));
        screen();
        if (rows.size() > limit) rows.resize(limit);
    }
    if (json) {
        send(dump(each(rows, [](const Record& r) {
            return Json{{"id", std::to_string(r.id)}, {"key", r.key}, {"content", r.text}};
        }), false));
    } else {
        for (const auto& r : rows) send(std::to_string(r.id) + "  [" + r.key + "]\n    " + r.text);
        if (rows.empty()) send("(no memories)");
    }
}

int run(int argc, char** argv) {
    std::map<std::string, std::string, std::less<>> options;
    std::vector<std::string> args(argv + 1, argv + argc);
    const bool compact = !args.empty() && args[0] == "compact";
    const bool verify = !args.empty() && args[0] == "verify";
    const bool lookup = !args.empty() && args[0] == "recall";
    if (compact || verify || lookup) args.erase(args.begin());
    std::optional<std::string> query;
    std::vector<std::string_view> allowed{"--db"};
    if (compact) allowed.push_back("--keep-revisions");
    else if (lookup) allowed.insert(allowed.end(), {"--k", "--json"});
    else if (!verify) allowed.insert(allowed.end(), {"--session", "--branch", "--models", "--fast"});
    for (std::size_t i = 0; i < args.size(); ++i) {
        if (lookup && (args[i] == "--" || !args[i].starts_with("-"))) {
            if (args[i] == "--") {
                ++i;
                if (i + 1 != args.size()) throw Usage("expected one final search after --");
            }
            if (query) throw Usage("expected one search");
            query = trimmed_query(args[i]);
            continue;
        }
        const auto equals = args[i].find('=');
        auto name = args[i].substr(0, equals);
        if (lookup && name == "-n") name = "--k";
        if (name == "--help" || name == "-h") { std::fputs(help, stdout); return 0; }
        if (name == "--version") { std::printf("teresis-agent %s\n", std::string(shared::version).c_str()); return 0; }
        const bool flag = name == "--fast" || name == "--json", optional = name == "--models";
        if (std::find(allowed.begin(), allowed.end(), name) == allowed.end()) throw Usage("unknown option " + name);
        if (options.contains(name)) throw Usage(name + " was given twice");
        const bool follows = i + 1 < args.size() && !args[i + 1].starts_with("--");
        if (equals != std::string::npos && !flag) options[name] = args[i].substr(equals + 1);
        else if (equals != std::string::npos) throw Usage(name + " takes no value");
        else if (!flag && follows) options[name] = args[++i];
        else if (flag || optional) options[name] = "";
        else throw Usage(name + " needs a value");
    }
    const auto need = [&](const char* name) -> const std::string& {
        const auto found = options.find(name);
        if (found == options.end() || found->second.empty()) throw Usage(std::string(name) + " is required");
        return found->second;
    };
    const auto& db = need("--db");
    if (!db.ends_with(".agent")) throw std::invalid_argument("use a separate .agent journal");
    if (lookup) {
        std::uint64_t limit = 8;
        if (options.contains("--k")) {
            Json k;
            k.kind = Json::number;
            k.text = need("--k");
            if (!k.whole(100, limit) || !limit) throw Usage("use --k between 1 and 100");
        }
        recall(db, query.value_or(""), limit, options.contains("--json"));
        return 0;
    }
    if (verify) {
        send(dump({{"verified", true}, {"revision", Store::verify_file(db)}}, true));
        return 0;
    }
    const auto path = std::filesystem::absolute(db).lexically_normal().string();
    if (compact) {
        Json keep;
        keep.kind = Json::number;
        keep.text = need("--keep-revisions");
        Revision count = 0;
        if (!keep.whole(~std::uint64_t{0}, count) || !count) throw std::invalid_argument("retain at least one revision");
        if (!std::filesystem::is_regular_file(path)) throw std::invalid_argument("expected an existing agent journal");
        send(dump({{"oldest_revision", Store(path).compact(count)}}, true));
        return 0;
    }
    const auto& session = need("--session");
    const bool fast = options.contains("--fast");
    Models models;
    if (const auto given = options.find("--models"); given != options.end())
        models = Models(given->second.empty() ? default_models() : given->second, fast);
    else if (fast) throw Usage("--fast needs --models");
    Server server(path, options.contains("--branch") ? options["--branch"] : "main", session, std::move(models));
    serve(server);
    return 0;
}
} // namespace

int main(int argc, char** argv) {
    try {
        return run(argc, argv);
    } catch (const Usage& e) {
        std::fprintf(stderr, "teresis-agent: %s\n%s", e.what(), help);
        return 2;
    } catch (const std::exception& e) {
        std::fprintf(stderr, "teresis-agent: %s\n", e.what());
        return 1;
    }
}
