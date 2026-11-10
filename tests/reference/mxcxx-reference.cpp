// Cross-check for the LCD packet framing.
//
// A byte-for-byte transcription of logilinux's `generateImagePackets()`
// (lib/src/devices/mx_keypad_device.cpp, MIT) covering the per-key path.
// tests/test_reference.py builds this, runs it against a real JPEG, and
// compares the result with mxconsole.protocol.image_packets(). If the Python
// port ever drifts from the reference implementation, that test fails.
//
// Usage:  mxcxx-reference <key-index> <jpeg-file>

#include <cstdint>
#include <cstdio>
#include <cstring>
#include <vector>
#include <algorithm>
#include <fstream>

using std::vector;

constexpr size_t MAX_PACKET_SIZE = 4095;
constexpr size_t LCD_SIZE = 118;

static const uint8_t PACKET_BASE_HEADER[4] = {0x14, 0xff, 0x02, 0x2b};
static const uint8_t PACKET1_GEOMETRY[6] = {0x01, 0x00, 0x01, 0x00, 0x00, 0x00};

static uint8_t gpwb(int index, bool isFirst, bool isLast) {
  uint8_t v = index | 0b00100000;
  if (isFirst) v |= 0b10000000;
  if (isLast) v |= 0b01000000;
  return v;
}

static vector<vector<uint8_t>> gen(int keyIndex, const vector<uint8_t> &jpeg) {
  const size_t P1H = 20, SUB = 5;
  int row = keyIndex / 3, col = keyIndex % 3;
  const uint16_t x = 23 + col * (118 + 40), y = 6 + row * (118 + 40);

  uint8_t h[P1H] = {0};
  memcpy(h, PACKET_BASE_HEADER, 4);
  h[4] = gpwb(1, true, jpeg.size() <= (MAX_PACKET_SIZE - P1H));
  memcpy(h + 5, PACKET1_GEOMETRY, 6);
  h[9] = (x >> 8) & 0xff;
  h[10] = x & 0xff;
  h[11] = (y >> 8) & 0xff;
  h[12] = y & 0xff;
  h[13] = (LCD_SIZE >> 8) & 0xff;
  h[14] = LCD_SIZE & 0xff;
  h[15] = (LCD_SIZE >> 8) & 0xff;
  h[16] = LCD_SIZE & 0xff;
  h[18] = (jpeg.size() >> 8) & 0xff;
  h[19] = jpeg.size() & 0xff;

  vector<vector<uint8_t>> res;
  vector<uint8_t> p1(MAX_PACKET_SIZE, 0);
  memcpy(p1.data(), h, P1H);
  size_t bc1 = std::min(jpeg.size(), MAX_PACKET_SIZE - P1H);
  if (bc1) memcpy(p1.data() + P1H, jpeg.data(), bc1);
  res.push_back(p1);

  size_t rem = jpeg.size() - bc1, off = bc1;
  int part = 2;
  while (rem > 0) {
    size_t bc = std::min(rem, MAX_PACKET_SIZE - SUB);
    vector<uint8_t> p(MAX_PACKET_SIZE, 0);
    uint8_t ph[SUB] = {0};
    memcpy(ph, PACKET_BASE_HEADER, 4);
    ph[4] = gpwb(part, false, rem - bc == 0);
    memcpy(p.data(), ph, SUB);
    memcpy(p.data() + SUB, jpeg.data() + off, bc);
    res.push_back(p);
    rem -= bc;
    off += bc;
    part++;
  }
  return res;
}

int main(int argc, char **argv) {
  if (argc < 3) {
    fprintf(stderr, "usage: %s <key-index> <jpeg-file>\n", argv[0]);
    return 2;
  }
  std::ifstream f(argv[2], std::ios::binary);
  if (!f) {
    fprintf(stderr, "cannot read %s\n", argv[2]);
    return 2;
  }
  vector<uint8_t> jpeg((std::istreambuf_iterator<char>(f)), {});
  auto pk = gen(atoi(argv[1]), jpeg);

  printf("count=%zu\n", pk.size());
  for (auto &p : pk) {
    for (size_t i = 0; i < 20; i++) printf("%02x", p[i]);
    printf("\n");
  }
  // FNV-style fold over every byte, so a difference anywhere fails the test.
  unsigned long long h = 5381;
  for (auto &p : pk)
    for (auto b : p) h = ((h << 5) + h) + b;
  printf("hash=%llx\n", h);
  return 0;
}
