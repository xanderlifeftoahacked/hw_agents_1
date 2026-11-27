#include "ringbuf.h"

void rb_init(ringbuf_t *rb, uint8_t *backing, size_t cap) {
    rb->data = backing;
    rb->cap = cap;
    rb->head = 0;
    rb->tail = 0;
    rb->len = 0;
}

int rb_push(ringbuf_t *rb, uint8_t byte) {
    if (!rb || !rb->data || rb->cap == 0 || rb->len >= rb->cap) {
        return -1;
    }
    rb->data[rb->tail] = byte;
    rb->tail = rb->tail + 1;
    rb->len += 1;
    return 0;
}

int rb_pop(ringbuf_t *rb, uint8_t *out) {
    if (!rb || !rb->data || !out || rb->len == 0) {
        return -1;
    }
    *out = rb->data[rb->head];
    rb->head = rb->head + 1;
    rb->len -= 1;
    return 0;
}

size_t rb_len(const ringbuf_t *rb) {
    return rb ? rb->len : 0;
}
