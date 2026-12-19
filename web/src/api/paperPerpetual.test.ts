import { describe, expect, it } from "vitest";
import { actionRejection, isPendingAction, isQuantity } from "./paperPerpetual";

const requestId = "e6bbd343-4ab9-4e05-8014-bc5c5b8d20a7";
const reject = (status: number, code: string) => ({ response: { status, data: { error: { code } } } });

describe("local paper perpetual input and recovery", () => {
  it("keeps decimal input as a string, rejecting invalid and zero quantities", () => {
    expect(["0.02", "0.000001", "1"].every(isQuantity)).toBe(true);
    expect(["", "0", "0.00000000", "1e-6", "-1", "0.000000001", "1.2.3"].some(isQuantity)).toBe(false);
  });

  it("restores an exact action with its original key, not incomplete or wrong-mode data", () => {
    expect(isPendingAction({ client_request_id: requestId, kind: "open", side: "LONG", quantity: "0.0200", leverage: 10 })).toBe(true);
    expect(isPendingAction({ client_request_id: requestId, kind: "close", position_id: "example-position" })).toBe(true);
    expect(isPendingAction({ client_request_id: requestId, kind: "scenario", scenario: "UP" })).toBe(true);
    expect(isPendingAction({ client_request_id: requestId, kind: "open", side: "BUY", quantity: "0.02", leverage: 10 })).toBe(false);
    expect(isPendingAction({ client_request_id: requestId, kind: "scenario", scenario: "42000" })).toBe(false);
    expect(isPendingAction({ kind: "close" })).toBe(false);
  });

  it("releases only known pre-commit business rejections; transport/auth/conflict stay unknown", () => {
    expect(actionRejection(reject(400, "insufficient_usdt"))).toContain("余额不足");
    expect(actionRejection(reject(409, "position_not_active"))).toContain("已不在持仓中");
    expect(actionRejection(reject(503, "paper_perpetual_unavailable"))).toBeNull();
    expect(actionRejection(reject(409, "idempotency_conflict"))).toBeNull();
    expect(actionRejection(reject(401, "position_not_active"))).toBeNull();
    expect(actionRejection(new Error("connection lost"))).toBeNull();
  });
});
