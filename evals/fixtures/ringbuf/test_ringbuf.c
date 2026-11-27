#include <assert.h>
#include <stdint.h>
#include <stdio.h>
#include "ringbuf.h"

int main(void) {
    uint8_t storage[8] = {0, 0, 0, 0, 0xAA, 0xBB, 0xCC, 0xDD};
    ringbuf_t rb;
    rb_init(&rb, storage, 4);

    assert(rb_len(&rb) == 0);
    uint8_t val = 0;
    assert(rb_pop(&rb, &val) == -1);

    assert(rb_push(&rb, 10) == 0);
    assert(rb_push(&rb, 20) == 0);
    assert(rb_push(&rb, 30) == 0);
    assert(rb_len(&rb) == 3);

    assert(rb_pop(&rb, &val) == 0 && val == 10);
    assert(rb_pop(&rb, &val) == 0 && val == 20);
    assert(rb_len(&rb) == 1);

    assert(rb_push(&rb, 40) == 0);
    assert(rb_push(&rb, 50) == 0);
    assert(rb_push(&rb, 60) == 0);
    assert(rb_len(&rb) == 4);
    assert(rb_push(&rb, 70) == -1);

    assert(storage[4] == 0xAA && storage[5] == 0xBB && storage[6] == 0xCC && storage[7] == 0xDD);

    uint8_t expected[4] = {30, 40, 50, 60};
    for (int i = 0; i < 4; i++) {
        assert(rb_pop(&rb, &val) == 0);
        assert(val == expected[i]);
    }
    assert(rb_len(&rb) == 0);
    assert(rb_pop(&rb, &val) == -1);

    printf("ALL RINGBUF TESTS PASSED\n");
    return 0;
}
