#include "db_probe.hpp"
#include <pqxx/pqxx>
#include <utility>

namespace {
bool checkDatabase() {
    try {
        // libpq reads PGHOST, PGPORT, PGDATABASE, PGUSER and PGPASSWORD.
        pqxx::connection db{"connect_timeout=2 options='-c statement_timeout=1500'"};
        pqxx::nontransaction tx{db};
        return tx.exec("SELECT 1")[0][0].as<int>() == 1;
    } catch (const std::exception &) {
        return false;
    }
}
}

DbProbe::DbProbe() : worker_(&DbProbe::run, this) {}

DbProbe::~DbProbe() {
    {
        std::lock_guard lock(mutex_);
        stopping_ = true;
    }
    wake_.notify_one();
    worker_.join();
}

bool DbProbe::submit(std::function<void(bool)> callback) {
    {
        std::lock_guard lock(mutex_);
        if (stopping_ || pending_) {
            return false;
        }
        pending_ = std::move(callback);
    }
    wake_.notify_one();
    return true;
}

void DbProbe::run() {
    for (;;) {
        std::unique_lock lock(mutex_);
        wake_.wait(lock, [this] { return stopping_ || pending_; });
        if (!pending_) {
            return;
        }
        auto callback = std::exchange(pending_, {});
        lock.unlock();
        callback(checkDatabase());
    }
}
