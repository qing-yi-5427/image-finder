// Prototype Node-API bridge for the Image Finder directory-order and tag-key paths.
#include <node_api.h>
#include <unicode/ucol.h>
#include <unicode/unorm2.h>
#include <unicode/ustring.h>
#include <limits>
#include <stdexcept>
#include <string>
#include <vector>

namespace {
struct Context { UCollator* collator; const UNormalizer2* nfkc; };

void check(napi_status status) {
  if (status != napi_ok) throw std::runtime_error("Invalid Node-API argument or result");
}
void checkIcu(UErrorCode status) {
  if (U_FAILURE(status)) throw std::runtime_error(u_errorName(status));
}
std::u16string text(napi_env env, napi_value value) {
  size_t length = 0;
  check(napi_get_value_string_utf16(env, value, nullptr, 0, &length));
  if (length > std::numeric_limits<int32_t>::max() / 4)
    throw std::length_error("Unicode input too large");
  std::u16string input(length + 1, 0);
  check(napi_get_value_string_utf16(env, value, input.data(), input.size(), &length));
  input.resize(length);
  return input;
}
template<bool normalizing>
napi_value transform(napi_env env, napi_callback_info info) {
  try {
    napi_value arg, result; size_t count = 1; void* data;
    check(napi_get_cb_info(env, info, &count, &arg, nullptr, &data));
    if (count != 1) throw std::runtime_error("One string is required");
    auto input = text(env, arg);
    std::vector<UChar> buffer(input.size() * 2 + 8);
    auto operate = [&](UErrorCode& status) {
      if constexpr (normalizing)
        return unorm2_normalize(static_cast<Context*>(data)->nfkc, input.data(),
            static_cast<int32_t>(input.size()), buffer.data(), static_cast<int32_t>(buffer.size()), &status);
      else return u_strToLower(buffer.data(), static_cast<int32_t>(buffer.size()), input.data(),
            static_cast<int32_t>(input.size()), "", &status);
    };
    UErrorCode status = U_ZERO_ERROR;
    int32_t size = operate(status);
    if (status == U_BUFFER_OVERFLOW_ERROR) {
      buffer.resize(static_cast<size_t>(size) + 1);
      status = U_ZERO_ERROR;
      size = operate(status);
    }
    checkIcu(status);
    check(napi_create_string_utf16(env, buffer.data(), size, &result));
    return result;
  } catch (const std::exception& e) { napi_throw_error(env, nullptr, e.what()); return nullptr; }
}

napi_value compare(napi_env env, napi_callback_info info) {
  try {
    napi_value args[2], result; size_t count = 2; void* data;
    check(napi_get_cb_info(env, info, &count, args, nullptr, &data));
    if (count != 2) throw std::runtime_error("Two strings are required");
    auto left = text(env, args[0]); auto right = text(env, args[1]);
    auto order = ucol_strcoll(static_cast<Context*>(data)->collator, left.data(),
        static_cast<int32_t>(left.size()), right.data(), static_cast<int32_t>(right.size()));
    check(napi_create_int32(env, order, &result)); return result;
  } catch (const std::exception& e) { napi_throw_error(env, nullptr, e.what()); return nullptr; }
}

void cleanup(void* data) {
  auto* ctx = static_cast<Context*>(data); ucol_close(ctx->collator); delete ctx;
}
napi_value initialize(napi_env env, napi_value exports) {
  UErrorCode status = U_ZERO_ERROR;
  auto* collator = ucol_open("zh_CN@collation=pinyin", &status);
  if (U_SUCCESS(status)) ucol_setAttribute(collator, UCOL_NUMERIC_COLLATION, UCOL_ON, &status);
  auto* nfkc = unorm2_getNFKCInstance(&status);
  if (U_FAILURE(status)) { ucol_close(collator); napi_throw_error(env, nullptr, u_errorName(status)); return nullptr; }
  auto* ctx = new Context{collator, nfkc};
  try {
    check(napi_add_env_cleanup_hook(env, cleanup, ctx));
    const napi_property_descriptor properties[] = {
      {"compare", nullptr, compare, nullptr, nullptr, nullptr, napi_default, ctx},
      {"nfkc", nullptr, transform<true>, nullptr, nullptr, nullptr, napi_default, ctx},
      {"lower", nullptr, transform<false>, nullptr, nullptr, nullptr, napi_default, ctx}
    };
    check(napi_define_properties(env, exports, 3, properties));
    return exports;
  } catch (const std::exception& e) { napi_throw_error(env, nullptr, e.what()); return nullptr; }
}
}
NAPI_MODULE(legacy_intl, initialize)
