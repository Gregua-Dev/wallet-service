#pragma once
#include <condition_variable>
#include <functional>
#include <mutex>
#include <thread>

class DbProbe {
public:
    DbProbe();
    ~DbProbe();
    bool submit(std::function<void(bool)> callback);

private:
    void run();
    std::mutex mutex_;
    std::condition_variable wake_;
    std::function<void(bool)> pending_;
    bool stopping_ = false;
    std::thread worker_;
};
