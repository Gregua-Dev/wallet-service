#include "domain/wallet.hpp"
#include <type_traits>

using namespace wallet;

template<class Error, class F>
void expectError(F action) {
    try {
        action();
    } catch (const Error &) {
        return;
    }
    throw std::logic_error("expected rejection");
}

int main() {
    constexpr auto max = std::numeric_limits<Cents>::max();
    static_assert(!std::is_constructible_v<Amount, double>);
    static_assert(!std::is_constructible_v<Balance, float>);
    static_assert(Balance{}.plus(Amount{max}).minus(Amount{max}).cents() == 0);
    static_assert(Balance{10000}.minus(Amount{8000}).cents() == 2000);
    expectError<std::invalid_argument>([] { Amount{0}; });
    expectError<std::invalid_argument>([] { Amount{std::numeric_limits<Cents>::min()}; });
    expectError<std::invalid_argument>([] { Balance{-1}; });
    expectError<std::out_of_range>([] { Amount{std::numeric_limits<std::uint64_t>::max()}; });
    expectError<std::overflow_error>([=] { Balance{max}.plus(Amount{1}); });
    expectError<std::domain_error>([] { Balance{}.minus(Amount{1}); });
    if (LedgerEntry{1, Purchase{OrderId{101}}, Amount{max}}.deltaCents() != -max) {
        return 1;
    }
}
