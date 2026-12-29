import * as React from "react";
import * as DialogPrimitive from "@radix-ui/react-dialog";
import { AnimatePresence, motion } from "framer-motion";
import { X } from "lucide-react";
import { Button } from "./button";

export function Drawer({
  open,
  onOpenChange,
  title,
  subtitle,
  children,
  footer,
  widthClass = "max-w-[600px]",
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  title: string;
  subtitle?: React.ReactNode;
  children: React.ReactNode;
  footer?: React.ReactNode;
  widthClass?: string;
}) {
  return (
    <DialogPrimitive.Root open={open} onOpenChange={onOpenChange}>
      <AnimatePresence>
        {open && (
          <DialogPrimitive.Portal forceMount>
            <DialogPrimitive.Overlay asChild forceMount>
              <motion.div
                initial={{ opacity: 0 }}
                animate={{ opacity: 1 }}
                exit={{ opacity: 0 }}
                transition={{ duration: 0.16, ease: "easeOut" }}
                className="fixed inset-0 z-40 bg-slate-900/25"
              />
            </DialogPrimitive.Overlay>
            <DialogPrimitive.Content asChild forceMount aria-describedby={undefined}>
              <motion.aside
                initial={{ x: "100%" }}
                animate={{ x: 0 }}
                exit={{ x: "100%" }}
                transition={{ duration: 0.2, ease: [0.22, 1, 0.36, 1] }}
                className={`fixed inset-y-0 right-0 z-50 flex w-full ${widthClass} flex-col bg-white border-l border-slate-200 focus:outline-none`}
              >
                <div className="flex items-start justify-between gap-4 border-b border-slate-200 px-5 py-4 shrink-0">
                  <div className="min-w-0">
                    <DialogPrimitive.Title className="text-base font-semibold text-slate-900 leading-snug break-words">
                      {title}
                    </DialogPrimitive.Title>
                    {subtitle && (
                      <div className="mt-1 text-xs text-slate-500 flex flex-wrap items-center gap-x-2 gap-y-1">
                        {subtitle}
                      </div>
                    )}
                  </div>
                  <DialogPrimitive.Close asChild>
                    <Button variant="ghost" size="icon" aria-label="Close panel" className="shrink-0 -mr-1.5 -mt-0.5">
                      <X className="h-4 w-4" />
                    </Button>
                  </DialogPrimitive.Close>
                </div>
                <div className="flex-1 overflow-y-auto px-5 py-4 space-y-5">{children}</div>
                {footer && (
                  <div className="flex items-center justify-between gap-3 border-t border-slate-200 bg-slate-50 px-5 py-3 shrink-0">
                    {footer}
                  </div>
                )}
              </motion.aside>
            </DialogPrimitive.Content>
          </DialogPrimitive.Portal>
        )}
      </AnimatePresence>
    </DialogPrimitive.Root>
  );
}

export function ConfirmDialog({
  open,
  onOpenChange,
  title,
  description,
  confirmLabel = "Confirm",
  onConfirm,
  loading = false,
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  title: string;
  description: string;
  confirmLabel?: string;
  onConfirm: () => void;
  loading?: boolean;
}) {
  return (
    <DialogPrimitive.Root open={open} onOpenChange={onOpenChange}>
      <DialogPrimitive.Portal>
        <DialogPrimitive.Overlay className="fixed inset-0 z-50 bg-slate-900/30" />
        <DialogPrimitive.Content className="fixed left-1/2 top-1/2 z-50 w-[92vw] max-w-md -translate-x-1/2 -translate-y-1/2 rounded-lg border border-slate-200 bg-white p-5 focus:outline-none">
          <DialogPrimitive.Title className="text-[15px] font-semibold text-slate-900">
            {title}
          </DialogPrimitive.Title>
          <DialogPrimitive.Description className="mt-1.5 text-[13px] leading-relaxed text-slate-600">
            {description}
          </DialogPrimitive.Description>
          <div className="mt-5 flex items-center justify-end gap-2">
            <DialogPrimitive.Close asChild>
              <Button variant="secondary" disabled={loading}>
                Cancel
              </Button>
            </DialogPrimitive.Close>
            <Button variant="destructive" loading={loading} onClick={onConfirm}>
              {confirmLabel}
            </Button>
          </div>
        </DialogPrimitive.Content>
      </DialogPrimitive.Portal>
    </DialogPrimitive.Root>
  );
}
